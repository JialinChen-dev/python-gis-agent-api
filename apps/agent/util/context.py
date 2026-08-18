"""短期记忆 = 上下文滑动窗口管理（对应策划方案 6.5.1 短期/会话级记忆）。

- estimate_tokens：中文启发式 token 估算（上下文百分比/预算依据）；
- build_context：从会话消息 + 滚动摘要构造注入 LLM 的 messages 与 context_percent；
- maybe_auto_summarize：窗口占用达到阈值时自动压缩最旧未摘要块（失败返回 failed 标记，由上层告知用户）；
- run_manual_summary：手动压缩全部未摘要消息（失败上抛，由视图映射 502）。

水位线约定：conversation.summary_upto_id 是只读标记，id <= 该值的 (user/assistant)
消息已折叠进 summary_text，build_context 只注入 id > 水位线的消息。

位置：`apps.agent.util`（多智能体共用，模型无关——面向会话对象编程，agent 字段隔离在上层）。
"""
import logging

from django.conf import settings

from apps.agent.models import ConversationMessage

from .llm_client import LlmError
from .summarize import _summary_reminder_text, summarize_messages

logger = logging.getLogger(__name__)


def _is_cjk(ch: str) -> bool:
    # CJK 统一表意文字（4E00-9FFF）/ 标点（3000-303F）/ 全角字符（FF00-FFEF）
    return (
        "一" <= ch <= "鿿"
        or "　" <= ch <= "〿"
        or "＀" <= ch <= "￯"
    )


def estimate_tokens(text: str) -> int:
    """中文启发式：CJK 每字约 factor 个 token，其余按 /divisor，+1 兜底。"""
    if not text:
        return 0
    cjk = sum(1 for ch in text if _is_cjk(ch))
    other = len(text) - cjk
    return int(cjk * settings.LLM_TOKEN_CJK_FACTOR
               + other / settings.LLM_TOKEN_LATIN_DIVISOR) + 1


def _summary_message(conversation):
    """把滚动摘要包装为一条 system 注入消息；无摘要返回 None。"""
    if not conversation.summary_text:
        return None
    text = (
        "以下为本次对话较早内容的摘要（供理解前文，勿遗漏其中已确认的模块/区域/参数/任务号）：\n"
        + conversation.summary_text
    )
    return {"role": "system", "content": text}


def build_context(conversation, system_prompt, reserve_tokens=None):
    """构建注入 LLM 的 messages 与元数据。

    约定：conversation.messages 中 id 最大者为「当前 user 消息」（调用前已持久化）。
    注入 = [system_prompt] + [摘要合成消息] + id>summary_upto_id 的最近 (user,assistant) 消息；
    摘要提醒消息（role=system）永不原文注入，避免浪费 token。
    返回 {messages, context_percent, window_size, summary_used, injected_tokens,
          summary_tokens, total_unsummarized}。
    """
    reserve = reserve_tokens if reserve_tokens is not None else settings.LLM_CONTEXT_RESERVE
    sys_tok = estimate_tokens(system_prompt)

    raw = list(
        conversation.messages
        .filter(id__gt=conversation.summary_upto_id or 0)
        .filter(role__in=["user", "assistant"])
        .order_by("id")
    )
    budget = max(0, settings.LLM_CONTEXT_MAX_TOKENS - sys_tok - reserve)

    summary_msg = _summary_message(conversation)
    sum_tok = estimate_tokens(summary_msg["content"]) if summary_msg else 0
    budget -= sum_tok

    # 从新到旧贪心填充，最新一条（当前 user 消息）无条件纳入
    injected = []
    used = 0
    newest = raw[-1] if raw else None
    for m in reversed(raw[:-1] if raw else []):
        t = estimate_tokens(m.content)
        if used + t <= budget:
            injected.append(m)
            used += t
        else:
            break
    injected.reverse()  # 恢复时间序
    if newest is not None:
        injected.append(newest)
        used += estimate_tokens(newest.content)

    messages = [{"role": "system", "content": system_prompt}]
    if summary_msg:
        messages.append(summary_msg)
    messages += [{"role": m.role, "content": m.content} for m in injected]

    total = sys_tok + sum_tok + used
    pct = min(100.0, round(total / settings.LLM_CONTEXT_MAX_TOKENS * 100, 1))
    return {
        "messages": messages,
        "context_percent": pct,
        "window_size": len(injected),
        "summary_used": summary_msg is not None,
        "injected_tokens": used,
        "summary_tokens": sum_tok,
        "total_unsummarized": len(raw),
    }


def _select_summary_chunk(conversation, max_tokens=None, max_messages=30):
    """取最旧的未摘要块（id 升序，token 累计不超过 max_tokens），用于压缩。"""
    limit = max_tokens or settings.LLM_CONTEXT_CHUNK_TOKENS
    chunk, used = [], 0
    qs = (
        conversation.messages
        .filter(id__gt=conversation.summary_upto_id or 0)
        .filter(role__in=["user", "assistant"])
        .order_by("id")[:max_messages]
    )
    for m in qs:
        t = estimate_tokens(m.content)
        if chunk and used + t > limit:
            break
        chunk.append(m)
        used += t
    return chunk


def _apply_summary(conversation, chunk, new_summary, system_prompt):
    """推进水位线 + 追加提醒消息 + 刷新 context_percent。返回重算后的 ctx dict。"""
    conversation.summary_text = new_summary
    conversation.summary_upto_id = max(m.id for m in chunk)
    reminder = _summary_reminder_text()
    ConversationMessage.objects.create(
        conversation=conversation, role="system",
        content=reminder, token_count=estimate_tokens(reminder),
    )
    ctx = build_context(conversation, system_prompt)
    conversation.context_percent = ctx["context_percent"]
    conversation.save(update_fields=[
        "summary_text", "summary_upto_id", "context_percent", "updated_at",
    ])
    return ctx


def maybe_auto_summarize(conversation, system_prompt):
    """窗口占用达到 LLM_CONTEXT_SUMMARY_RATIO 时压缩最旧未摘要块。

    失败不静默：LlmError 时返回 {triggered: False, failed: True, error}，
    由上层（service）随响应向用户告知，绝不静默吞掉。
    返回 {triggered, summary?, summary_upto_id?, summarized_count?, context_percent?}。
    """
    cur = build_context(conversation, system_prompt)
    if cur["context_percent"] < settings.LLM_CONTEXT_SUMMARY_RATIO * 100:
        return {"triggered": False}
    chunk = _select_summary_chunk(conversation)
    if not chunk:
        return {"triggered": False}
    try:
        new_summary = summarize_messages(
            [{"role": m.role, "content": m.content} for m in chunk],
            existing_summary=conversation.summary_text,
        )
    except LlmError as exc:
        logger.warning("auto_summarize 失败（将告知用户）：%s", exc)
        return {"triggered": False, "failed": True, "error": f"上下文自动压缩失败：{exc}"}

    ctx = _apply_summary(conversation, chunk, new_summary, system_prompt)
    return {
        "triggered": True,
        "summary": new_summary,
        "summary_upto_id": conversation.summary_upto_id,
        "summarized_count": len(chunk),
        "context_percent": ctx["context_percent"],
    }


def run_manual_summary(conversation, system_prompt):
    """手动压缩全部未摘要消息。LlmError 上抛（用户主动操作应报错）。"""
    chunk = _select_summary_chunk(
        conversation,
        max_tokens=settings.LLM_CONTEXT_MAX_TOKENS,  # 手动一次尽量全压
    )
    if not chunk:
        return {
            "summary": conversation.summary_text,
            "summary_upto_id": conversation.summary_upto_id,
            "summarized_messages": 0,
            "context_percent": build_context(conversation, system_prompt)["context_percent"],
            "summary_triggered": False,
        }
    new_summary = summarize_messages(
        [{"role": m.role, "content": m.content} for m in chunk],
        existing_summary=conversation.summary_text,
    )
    ctx = _apply_summary(conversation, chunk, new_summary, system_prompt)
    return {
        "summary": new_summary,
        "summary_upto_id": conversation.summary_upto_id,
        "summarized_messages": len(chunk),
        "context_percent": ctx["context_percent"],
        "summary_triggered": True,
    }
