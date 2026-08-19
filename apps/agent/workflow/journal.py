"""磁盘 journal（docs/WorkflowTool工作流工具方案.md §4）。

```
MEDIA_ROOT/workflow_journals/<run_id>/        # run_id=uuid4 hex；防路径遍历
├── state.json       # {run_id, workflow_id, conversation_id, status, inputs(sanitized),
│                    #   steps:[{id, hash, status, cache_hit, result_ref}], pending_confirm,
│                    #   summary?, created_at, updated_at}
├── events.jsonl     # 生命周期事件流（步骤级，冗余可审计）
└── results/<step_id>.json   # 每步结构化结果（渲染图/base64 大对象不落盘）
```

- **缓存键 = 步骤哈希**：`sha256(json.dumps({node, inputs, prompt_version}))`；
  resume 时 hash 相同且结果存在 → 复用（cache hit 事件）；
- **大对象不进 journal**：渲染图/base64 预览不落盘（现渲染，与 `_persist_sanitized`
  剥离预览一致）；
- **安全**：inputs 落盘前 sanitize（tif 路径截断 basename）；resume 校验
  `conversation_id` 一致防串用（resume.py）；run_id 严格 uuid hex 校验防路径遍历；
- **清理**：`cleanup_expired_journals()` 挂靠现有 cleanup 端点
  （`WORKFLOW_JOURNAL_TTL`，默认 604800 = 7 天）。

Redis/DB 不可用不影响 journal（纯磁盘），任何读写异常按调用方语义优雅降级。
"""
import hashlib
import json
import logging
import os
import shutil
import time
import uuid
from pathlib import Path

from django.conf import settings

from . import states

logger = logging.getLogger(__name__)

_PROMPT_VERSION = "workflow-v1"  # 提示词/执行语义版本（变更 → 全部步骤缓存失效）


def journal_root() -> Path:
    """journal 根目录（settings.WORKFLOW_JOURNAL_ROOT，缺省 MEDIA_ROOT/workflow_journals）。"""
    root = getattr(settings, "WORKFLOW_JOURNAL_ROOT", None)
    if not root:
        root = Path(getattr(settings, "MEDIA_ROOT", "media")) / "workflow_journals"
    return Path(root)


def _run_dir(run_id: str) -> Path:
    """run 目录；run_id 必须为 32 位小写 hex（防路径遍历）。"""
    if (
        not isinstance(run_id, str) or len(run_id) != 32
        or not all(c in "0123456789abcdef" for c in run_id)
    ):
        raise ValueError(f"非法 run_id: {run_id!r}")
    return journal_root() / run_id


def new_run_id() -> str:
    return uuid.uuid4().hex


# ---------------- sanitize（落盘前）----------------
def _sanitize_value(value):
    """递归 sanitize：文件路径（带扩展名）截断为 basename（防服务器路径泄露）。

    判定规则：含 "/" 或 "\\" 且末段带扩展名（"."）→ 文件路径 → basename；
    不含扩展名但超长（>40）→ 截断；普通文本原样保留（如 requirement 里的
    "2024/2025 对比" 不会被误伤）。
    """
    if isinstance(value, dict):
        return {k: _sanitize_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_sanitize_value(v) for v in value]
    if isinstance(value, str) and ("/" in value or "\\" in value):
        base = os.path.basename(value.replace("\\", "/"))
        if "." in base:  # 文件路径特征（末段带扩展名）
            return base
        if len(value) > 40:
            return value[:40] + "…"
    return value


def sanitize_inputs(inputs) -> dict:
    """inputs 落盘前 sanitize：tif 路径等长字符串截断 basename。"""
    return _sanitize_value(inputs or {})


# ---------------- 步骤哈希（缓存键）----------------
def step_hash(node, resolved_inputs, prompt_version: str = None) -> str:
    """步骤哈希：sha256({node(除 id), inputs, prompt_version})。

    同节点 + 同解析输入 + 同 prompt 版本 → 同哈希（resume 缓存复用）；
    改参数（inputs_override 或上游结果变化）→ 哈希变化 → 重跑该步骤。
    """
    payload = {
        "node": {k: v for k, v in node.items() if k != "id"},
        "inputs": resolved_inputs,
        "prompt_version": prompt_version or _PROMPT_VERSION,
    }
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


# ---------------- 读写 ----------------
def create_journal(run_id: str, workflow_id: str, conversation_id, inputs) -> dict:
    """登记一个排队中的 workflow 运行（start_workflow 调用）。返回 state dict。"""
    rdir = _run_dir(run_id)
    rdir.mkdir(parents=True, exist_ok=True)
    state = {
        "run_id": run_id,
        "workflow_id": workflow_id,
        "conversation_id": conversation_id,
        "status": states.QUEUED,
        "inputs": sanitize_inputs(inputs),
        "steps": [],
        "pending_confirm": None,
        "summary": None,
        "created_at": _now_iso(),
        "updated_at": _now_iso(),
    }
    write_state(run_id, state)
    return state


def read_state(run_id: str) -> dict | None:
    """读 state.json；不存在/损坏/读取异常返回 None（绝不抛）。"""
    try:
        path = _run_dir(run_id) / "state.json"
        if not path.exists():
            return None
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else None
    except Exception:  # noqa: BLE001 —— journal 损坏不阻断
        logger.warning("workflow journal 读取失败: %s", run_id)
        return None


def write_state(run_id: str, state: dict) -> bool:
    """写 state.json（原子：先写临时文件再替换，防半写损坏）。"""
    try:
        rdir = _run_dir(run_id)
        rdir.mkdir(parents=True, exist_ok=True)
        state = dict(state)
        state["updated_at"] = _now_iso()
        tmp = rdir / "state.json.tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(state, fh, ensure_ascii=False, indent=2, default=str)
        os.replace(tmp, rdir / "state.json")
        return True
    except Exception:  # noqa: BLE001
        logger.warning("workflow journal 写入失败: %s", run_id)
        return False


def append_event(run_id: str, event: dict) -> bool:
    """追加一条生命周期事件（events.jsonl，冗余可审计）。"""
    try:
        rdir = _run_dir(run_id)
        rdir.mkdir(parents=True, exist_ok=True)
        line = json.dumps({**(event or {}), "ts": _now_iso()}, ensure_ascii=False)
        with open(rdir / "events.jsonl", "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
        return True
    except Exception:  # noqa: BLE001 —— 审计日志失败不影响主链路
        return False


def save_result(run_id: str, step_id: str, result) -> bool:
    """每步结构化结果落盘 results/<step_id>.json（大对象不落盘，调用方裁剪）。"""
    try:
        rdir = _run_dir(run_id) / "results"
        rdir.mkdir(parents=True, exist_ok=True)
        with open(rdir / f"{_safe_step_id(step_id)}.json", "w", encoding="utf-8") as fh:
            json.dump(result, fh, ensure_ascii=False, default=str)
        return True
    except Exception:  # noqa: BLE001
        logger.warning("workflow 步骤结果写入失败: %s/%s", run_id, step_id)
        return False


def load_result(run_id: str, step_id: str):
    """读步骤结果；无/损坏返回 None。"""
    try:
        path = _run_dir(run_id) / "results" / f"{_safe_step_id(step_id)}.json"
        if not path.exists():
            return None
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:  # noqa: BLE001
        return None


def result_exists(run_id: str, step_id: str) -> bool:
    try:
        return (_run_dir(run_id) / "results" / f"{_safe_step_id(step_id)}.json").exists()
    except Exception:  # noqa: BLE001
        return False


def _safe_step_id(step_id) -> str:
    """步骤 id 用作文件名：仅保留安全字符，防路径遍历。"""
    return "".join(c for c in str(step_id) if c.isalnum() or c in ("-", "_")) or "step"


def update_step(run_id: str, step_id: str, **fields) -> bool:
    """更新 state.steps 中某步骤的字段（按 step_id 匹配，无则追加）。"""
    state = read_state(run_id)
    if state is None:
        return False
    steps = list(state.get("steps") or [])
    record = next((s for s in steps if s.get("id") == step_id), None)
    if record is None:
        record = {"id": step_id}
        steps.append(record)
    record.update(fields)
    record["updated_at"] = _now_iso()
    state["steps"] = steps
    return write_state(run_id, state)


def read_steps(run_id: str) -> list:
    state = read_state(run_id)
    return list((state or {}).get("steps") or [])


def set_pending_confirm(run_id: str, confirm_id: str, step_id=None) -> bool:
    """记录当前挂起的确认点（journal 冗余持久化；断连重连复用同一 confirm_id）。"""
    state = read_state(run_id)
    if state is None:
        return False
    state["pending_confirm"] = {"confirm_id": confirm_id, "step_id": step_id}
    return write_state(run_id, state)


def clear_pending_confirm(run_id: str) -> bool:
    state = read_state(run_id)
    if state is None:
        return False
    state["pending_confirm"] = None
    return write_state(run_id, state)


def mark_terminal(run_id: str, status: str) -> bool:
    """终态落 journal（done/cancelled/failed）。"""
    if status not in states.TERMINAL:
        status = states.FAILED
    state = read_state(run_id)
    if state is None:
        return False
    state["status"] = status
    return write_state(run_id, state)


def _now_iso() -> str:
    import datetime

    return datetime.datetime.now().isoformat(timespec="seconds")


# ---------------- 清理 ----------------
def cleanup_expired_journals() -> int:
    """删除超过 WORKFLOW_JOURNAL_TTL 的 journal 目录，返回删除数（挂靠 cleanup 端点）。"""
    ttl = int(getattr(settings, "WORKFLOW_JOURNAL_TTL", 604800))
    root = journal_root()
    if not root.exists():
        return 0
    cutoff = time.time() - ttl
    deleted = 0
    for d in root.iterdir():
        try:
            if d.is_dir() and d.stat().st_mtime < cutoff:
                shutil.rmtree(d, ignore_errors=True)
                deleted += 1
        except OSError:
            continue
    if deleted:
        logger.info("workflow journal 清理 %d 个过期运行", deleted)
    return deleted


__all__ = [
    "journal_root", "new_run_id", "sanitize_inputs", "step_hash",
    "create_journal", "read_state", "write_state", "append_event",
    "save_result", "load_result", "result_exists", "update_step", "read_steps",
    "set_pending_confirm", "clear_pending_confirm", "mark_terminal",
    "cleanup_expired_journals",
]
