"""视觉 VLM（阶段零 A1 precheck）：多模态质量预检。

- `vision_chat`：DashScope compatible-mode 多模态调用（复用 llm_client._chat）。
- `run_precheck_vision`：服务入口，内部捕获一切异常返回降级 dict，**绝不向上抛**。
  调用方（precheck.py）据此进入「询问用户是否降级」流程，而非静默放行。
- `decide_verdict`：云量/条带阈值判定（仅对可用的视觉结果调用）。
"""
import json
import logging
import re

from django.conf import settings

from . import llm_client

logger = logging.getLogger(__name__)

_SYSTEM_PROMPT = "你是遥感影像质量评估专家，只输出 JSON。"


def _should_disable_thinking(model):
    """是否对当前视觉模型关 thinking：仅配置开启且模型名以 qwen 开头时注入 enable_thinking=false。

    qwen3 系列默认可能输出 reasoning_content 抢占 max_tokens 预算，导致工具调用截断/未生成
    （VLM 矢量面精修常见「未提交 finalize_polygon」根因）。非 qwen 模型（本地 vLLM/其它）不注入，
    避免兼容服务因未知字段报错。
    """
    return bool(
        getattr(settings, "LLM_VISION_DISABLE_THINKING", True)
        and model
        and str(model).lower().startswith("qwen")
    )


def _sanitize_tag_value(value, max_len=50) -> str:
    """清洗 TIF tag 值供 prompt 注入：去控制字符 + 截断。"""
    text = str(value)
    clean = "".join(ch for ch in text if ch.isprintable()).strip()
    return clean[:max_len]


def build_precheck_prompt(meta: dict) -> str:
    """构造多模态 user 文本：注入影像元数据，要求 VLM 只输出 JSON。"""
    sensor = (meta.get("sensor") or {}).get("family") or "未知"
    bbox = meta.get("bounds_4326")
    center = ""
    if bbox and len(bbox) == 4:
        center = (
            f"中心坐标（约）: lon {bbox[0]:.4f}~{bbox[2]:.4f}, "
            f"lat {bbox[1]:.4f}~{bbox[3]:.4f}"
        )
    tags = meta.get("tags") or {}
    # 客户端自有 tag 拼 prompt 前清洗：去控制字符 + 截断，避免注入/超长
    cloud_tag = _sanitize_tag_value(tags.get("CLOUD_COVER"))
    size_kb = round((meta.get("file_size") or 0) / 1024)
    prompt = (
        "对给定的遥感影像缩略图进行质量评估。只输出一个 JSON 对象，键如下：\n"
        '{ "cloud_pct": 云量百分比 0~100 浮点数, '
        '"stripe_score": 条带/传感器坏道严重度 0~100 浮点数（0=无条带, 100=严重）, '
        '"reason": 一句话中文说明 }\n'
        "不要输出解释、markdown 代码块或其它字符。\n\n"
        f"影像元数据：传感器={sensor}，波段数={meta.get('count')}，{center}"
    )
    if cloud_tag:
        prompt += f"；产品自报云量={cloud_tag}（以目视为准）"
    prompt += f"；文件大小约 {size_kb} KB"
    return prompt


def vision_chat(messages, *, timeout=None, temperature=0.01, max_tokens=None,
                tools=None, tool_choice=None, model=None, cancel_check=None):
    """多模态 chat/completions 调用，返回 choices[0].message（dict）。

    模型缺省用 LLM_VISION_MODEL（qwen3-vl-flash），可按调用传 model 覆盖
    （如精修路径用更强的 LLM_VECTOR_REFINE_MODEL）；超时用 LLM_VISION_TIMEOUT；
    **key/base_url 独立配置**：优先 LLM_VISION_API_KEY / LLM_VISION_BASE_URL，
    未设则回退文本链路配置（LLM_API_KEY / LLM_BASE_URL），向后兼容。
    tools/tool_choice 存在时以 Function Calling 请求，模型可能返回 tool_calls
    （供 bbox 修正 Agent 的工具循环使用）。
    cancel_check：可选取消回调（用户点击「停止」后命中抛 LlmCancelled）。
    失败抛 LlmError/LlmUnconfigured。temperature 用 0.01 而非 0：评估类任务保确定性，
    又避开部分兼容服务拒绝 0。
    """
    payload = {
        "model": model or settings.LLM_VISION_MODEL or settings.LLM_MODEL,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens or settings.LLM_VISION_MAX_TOKENS,
    }
    if _should_disable_thinking(payload["model"]):
        # DashScope compatible-mode 顶层字段；避免 qwen3 思考模式耗尽输出预算不出工具调用
        payload["enable_thinking"] = False
    if tools:
        payload["tools"] = tools
        payload["tool_choice"] = tool_choice or "auto"
    return llm_client._chat(
        payload,
        timeout=timeout or settings.LLM_VISION_TIMEOUT,
        api_key=settings.LLM_VISION_API_KEY or settings.LLM_API_KEY,
        base_url=settings.LLM_VISION_BASE_URL or settings.LLM_BASE_URL,
        cancel_check=cancel_check,
    )


def run_precheck_vision(thumbnail_b64: str, meta: dict) -> dict:
    """对 512px 缩略图跑视觉质检，返回 {cloud_pct, stripe_score, reason, degraded}。

    任何失败（未配置/网络/超时/输出不可解析/无有效云量）→ 降级 dict（degraded=True），
    由上层转「询问用户是否降级」。本函数绝不抛异常。
    """
    try:
        messages = [
            {"role": "system", "content": _SYSTEM_PROMPT},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": build_precheck_prompt(meta)},
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:image/jpeg;base64,{thumbnail_b64}"},
                    },
                ],
            },
        ]
        msg = vision_chat(messages)
        content = msg.get("content")
        if not isinstance(content, str) or not content.strip():
            return _fallback_quality("VLM 未返回文本内容")
        parsed = _extract_json(content)
        if parsed is None:
            return _fallback_quality("VLM 输出无法解析为 JSON")
        quality = _validate_and_clamp(parsed)
        if quality["cloud_pct"] is None:
            return _fallback_quality("VLM 未返回有效云量百分比")
        quality["degraded"] = False
        return quality
    except Exception as exc:  # noqa: BLE001 —— 熔断红线：视觉失败绝不中断主链路
        logger.exception("run_precheck_vision 调用失败")
        return _fallback_quality(f"VLM 调用失败：{exc}")


def _fallback_quality(reason: str) -> dict:
    return {"cloud_pct": None, "stripe_score": None, "reason": reason, "degraded": True}


def _extract_json(content: str):
    """从 VLM 文本提取 JSON 对象：剥 ```json 围栏 + 首尾 {} 切片。失败返回 None。"""
    if not isinstance(content, str):
        return None
    text = content.strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
        text = re.sub(r"\s*```\s*$", "", text)
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end <= start:
        return None
    try:
        parsed = json.loads(text[start:end + 1])
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _validate_and_clamp(parsed: dict) -> dict:
    """归一化 VLM 输出：'20%'/字符串/越界 → 0~100 浮点；非法置默认；reason 强制 str。"""

    def _num(key, default=None):
        val = parsed.get(key)
        if isinstance(val, bool):
            return default
        if isinstance(val, (int, float)):
            num = float(val)
        elif isinstance(val, str):
            try:
                num = float(val.strip().rstrip("%").strip())
            except ValueError:
                return default
        else:
            return default
        return round(max(0.0, min(100.0, num)), 1)

    reason = parsed.get("reason")
    return {
        "cloud_pct": _num("cloud_pct"),
        "stripe_score": _num("stripe_score", default=0.0),
        "reason": reason if isinstance(reason, str) and reason.strip() else "（无说明）",
    }


def decide_verdict(quality: dict, *, cloud_threshold=None, stripe_threshold=None) -> str:
    """按云量/条带阈值判定 verdict。仅对可用的视觉结果调用。

    pass（云量<=阈值且无条带） / reject（云量>阈值，建议换时相）
    / pass_with_flag（条带明显或读不到云量——打标放行，不拦截主链路）。
    """
    cloud = quality.get("cloud_pct")
    stripe = quality.get("stripe_score")
    if cloud is None:
        return "pass_with_flag"
    cloud_threshold = (
        cloud_threshold
        if cloud_threshold is not None
        else settings.PRECHECK_CLOUD_THRESHOLD
    )
    stripe_threshold = (
        stripe_threshold
        if stripe_threshold is not None
        else settings.PRECHECK_STRIPE_THRESHOLD
    )
    if cloud > cloud_threshold:
        return "reject"
    if stripe is not None and stripe >= stripe_threshold:
        return "pass_with_flag"
    return "pass"
