"""RAG 知识库：docs/*.md 切块 + embedding 向量检索（内存 numpy）+ 关键词降级。

流程：
  1. 首次 search 时扫描 LLM_RAG_KB_DIR 下 *.md，按标题切块（惰性构建 + 300s 缓存）；
  2. 切块文本一次性批量调用 embeddings API 转向量，堆叠为归一化 numpy 矩阵存内存；
  3. 查询时用户问题同款 API 转查询向量，余弦相似度取 top-k；
  4. embedding API 不可用（未配置/网络/接口错误）→ 降级字符 bigram 关键词检索，
     降级一律通过 search() 返回的 notice 告知上层，由上层向用户展示，绝不静默。

设计约束：文件量小（docs ~4 份 md），不使用向量数据库，不做多路召回；
         预留 get_knowledge_base() 入口，未来切 pgvector/Milvus 只需替换类实现。
"""
import logging
import os
import re
import time

import numpy as np
import requests
from django.conf import settings

logger = logging.getLogger(__name__)

_KB_CACHE_SECONDS = 300
_CHUNK_MAX_CHARS = 800
_EMBED_BATCH = 10
# embedding 批并发：docs 多份 md 切块后 batch 常达几十批，串行外呼每批 2-4s → 数十秒
# 卡住普通对话(撞 kb 意图)。小并发把构建压缩到秒级；任一 batch 失败仍整体降级关键词，
# 不改动降级语义。设为 1 可回退串行行为。
_EMBED_WORKERS = 4
_HEADING_RE = re.compile(r"^#{1,3}\s+(.+?)\s*$")


class EmbeddingUnavailable(Exception):
    """embedding API 不可用（未配置/网络/接口错误），触发关键词检索降级。"""


def embedding_endpoint() -> str:
    """从 LLM_EMBEDDING_URL / LLM_BASE_URL 推导 OpenAI 兼容 /embeddings 端点。"""
    base = (settings.LLM_EMBEDDING_URL or settings.LLM_BASE_URL or "").strip().rstrip("/")
    if not base:
        raise EmbeddingUnavailable("未配置 LLM_BASE_URL / LLM_EMBEDDING_URL，无法调用 embedding")
    if base.endswith("/embeddings"):
        return base
    if base.endswith("/chat/completions"):
        return base[: -len("/chat/completions")] + "/embeddings"
    if base.endswith("/v1"):
        return f"{base}/embeddings"
    return f"{base}/v1/embeddings"


def _embed_batch(batch, headers):
    """嵌入单个 batch（≤ _EMBED_BATCH 条），返回该批向量列表；失败抛 EmbeddingUnavailable。"""
    try:
        resp = requests.post(
            embedding_endpoint(),
            json={"model": settings.LLM_EMBEDDING_MODEL, "input": batch},
            headers=headers,
            timeout=settings.LLM_TIMEOUT,
            # 直连 embedding API，不走系统代理（同 llm_client，见该处注释）
            proxies={"http": None, "https": None},
        )
    except requests.RequestException as exc:
        raise EmbeddingUnavailable(f"embedding 请求失败：{exc}")
    if resp.status_code >= 400:
        raise EmbeddingUnavailable(
            f"embedding 接口返回 {resp.status_code}：{resp.text[:200]}"
        )
    data = resp.json()
    items = data.get("data") or []
    if len(items) != len(batch):
        raise EmbeddingUnavailable("embedding 响应条数与请求不匹配")
    out = []
    for item in items:
        vec = item.get("embedding")
        if not vec:
            raise EmbeddingUnavailable("embedding 响应缺少向量")
        out.append([float(x) for x in vec])
    return out


def embed_texts(texts):
    """批量调用 embeddings API，返回 numpy [N, D] 矩阵；任一 batch 失败抛 EmbeddingUnavailable。

    batch 之间**小并发**（_EMBED_WORKERS）加速：docs 切块后 batch 常达几十批，串行外呼
    单次构建可到数十秒（实测 ~76s），是普通对话撞 kb 意图响应卡住的主因；并发压到秒级。
    """
    from concurrent.futures import ThreadPoolExecutor

    headers = {"Content-Type": "application/json"}
    api_key = getattr(settings, "LLM_EMBEDDING_API_KEY", "") or settings.LLM_API_KEY
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    batches = [texts[i:i + _EMBED_BATCH] for i in range(0, len(texts), _EMBED_BATCH)]
    if not batches:
        return np.asarray([], dtype=np.float64)

    workers = min(len(batches), max(1, int(getattr(settings, "RAG_EMBED_WORKERS", _EMBED_WORKERS))))
    vectors = []
    try:
        with ThreadPoolExecutor(max_workers=workers) as ex:
            for vs in ex.map(lambda b: _embed_batch(b, headers), batches):
                vectors.extend(vs)
    except EmbeddingUnavailable:
        raise
    return np.asarray(vectors, dtype=np.float64)


def chunk_markdown(path):
    """按标题（#/##/###）切块，返回 [(title, text)]；无标题段落归入「（前言）」。"""
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        content = f.read()
    chunks = []
    current_title = "（前言）"
    buf = []

    def flush():
        nonlocal buf
        text = "\n".join(buf).strip()
        if text:
            chunks.append((current_title, text))
        buf = []

    for line in content.splitlines():
        m = _HEADING_RE.match(line.strip())
        if m:
            flush()
            current_title = m.group(1).strip()
            continue
        if buf and len("\n".join(buf)) + len(line) > _CHUNK_MAX_CHARS:
            flush()
        buf.append(line)
    flush()
    return chunks


def _bigrams(text):
    """字符级 bigram 词频（去空白），供关键词降级检索打分。"""
    t = re.sub(r"\s+", "", text or "")
    out = {}
    for i in range(len(t) - 1):
        b = t[i:i + 2]
        out[b] = out.get(b, 0) + 1
    return out


class KnowledgeBase:
    """内存向量知识库：切块 → 批量 embedding → numpy 余弦检索。

    search() 返回 (hits, notice)：hits 为 [{source, title, text, score}]；
    notice 为降级/异常告知文本（None 表示一切正常），供上层向用户展示。
    """

    def __init__(self):
        self._chunks = []  # [{source, title, text}]
        self._vectors = None  # 归一化 numpy [N, D]
        self._built_at = 0.0
        self._build_failed = False

    # ---------------- 索引构建 ----------------
    def _load_chunks(self):
        kb_dir = getattr(settings, "LLM_RAG_KB_DIR", "") or ""
        if not kb_dir or not os.path.isdir(kb_dir):
            return []
        try:
            names = sorted(os.listdir(kb_dir))
        except OSError:
            return []
        chunks = []
        for name in names:
            if not name.endswith(".md"):
                continue
            try:
                for title, text in chunk_markdown(os.path.join(kb_dir, name)):
                    # 标题并入正文参与检索：标题是本块核心语义，关键词/向量均依赖它
                    chunks.append({
                        "source": name,
                        "title": title,
                        "text": f"{title}\n\n{text}" if title != "（前言）" else text,
                    })
            except OSError:
                continue
        return chunks

    def _ensure_index(self):
        """惰性构建 + 缓存；embedding 失败置 build_failed（返回告知文本，下次调用重试）。"""
        now = time.monotonic()
        if self._vectors is not None and now - self._built_at < _KB_CACHE_SECONDS:
            return None
        if self._build_failed and now - self._built_at < _KB_CACHE_SECONDS:
            return "知识库向量索引暂不可用，本次回答基于关键词匹配结果"
        self._chunks = self._load_chunks()
        self._vectors = None
        self._build_failed = False
        self._built_at = now
        if not self._chunks:
            return None
        try:
            vecs = embed_texts([c["text"] for c in self._chunks])
        except EmbeddingUnavailable as exc:
            self._build_failed = True
            logger.warning("知识库向量化失败，降级关键词检索：%s", exc)
            return f"向量检索暂不可用（{exc}），本次回答基于关键词匹配结果"
        norms = np.linalg.norm(vecs, axis=1, keepdims=True)
        norms[norms == 0] = 1.0
        self._vectors = vecs / norms
        return None

    # ---------------- 检索 ----------------
    def _keyword_search(self, query, top_k):
        """字符 bigram 词频打分降级检索（无 embedding 依赖，离线可用）。"""
        q_bigrams = _bigrams(query)
        if not q_bigrams:
            return []
        scored = []
        for c in self._chunks:
            tb = _bigrams(c["text"])
            if not tb:
                continue
            score = sum(tb.get(b, 0) for b in q_bigrams) / (len(tb) or 1)
            scored.append((score, c))
        scored.sort(key=lambda x: -x[0])
        return [
            dict(c, score=round(s, 4)) for s, c in scored[:top_k] if s > 0
        ]

    def search(self, query, top_k=None):
        """向量检索 top-k；任何降级/异常通过 notice 告知，绝不静默。"""
        if not getattr(settings, "LLM_RAG_ENABLED", True):
            return [], "RAG 知识库功能已关闭"
        top_k = top_k or getattr(settings, "LLM_RAG_TOP_K", 4)
        notice = self._ensure_index()
        if not self._chunks:
            return [], "知识库为空（未找到可检索的项目文档）"
        if self._vectors is None:
            hits = self._keyword_search(query, top_k)
            return hits, notice or "向量检索暂不可用，已降级为关键词匹配"
        try:
            qv = np.asarray(embed_texts([query]), dtype=np.float64)
        except EmbeddingUnavailable as exc:
            logger.warning("查询向量化失败，降级关键词检索：%s", exc)
            return self._keyword_search(query, top_k), f"向量检索暂不可用（{exc}），已降级为关键词匹配"
        qv = qv / max(float(np.linalg.norm(qv)), 1e-12)
        scores = self._vectors @ qv.reshape(-1)
        hits = []
        for idx in np.argsort(-scores)[:top_k]:
            s = float(scores[int(idx)])
            if s <= 0:
                continue
            c = self._chunks[int(idx)]
            hits.append({
                "source": c["source"],
                "title": c["title"],
                "text": c["text"],
                "score": round(s, 4),
            })
        return hits, None


_kb = None


def get_knowledge_base():
    """进程级单例入口（未来可平滑替换为 pgvector/Milvus 实现）。"""
    global _kb
    if _kb is None:
        _kb = KnowledgeBase()
    return _kb
