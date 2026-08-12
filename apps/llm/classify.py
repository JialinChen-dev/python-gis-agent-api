"""四类意图分类：parse（参数检测）/ kb（项目知识问答）/ direct（直接回答）/ search（联网搜索）。

仅一次短 LLM 调用，只输出 JSON {"intent": "parse"|"kb"|"direct"|"search"}。
任何失败（未配置/网络/输出不可解析）→ 回退 "parse" 并携带 notice 告知文本，
由上层随响应展示给用户，绝不静默降级。
"""
import logging

from .llm_client import chat_completion
from .vision import _extract_json

logger = logging.getLogger(__name__)

VALID_INTENTS = ("parse", "kb", "direct", "search")

_SYSTEM_PROMPT = (
    "你是对话意图路由器，只输出 JSON，不要输出任何其它字符。\n"
    '输出格式：{"intent": "<类别>", "reason": "<一句话理由>"}\n'
    "类别定义：\n"
    '- "parse"：用户要发起遥感影像检测/参数解析（描述检测需求、区域、水体、算法参数等），'
    '例如"分析太湖西北部叶绿素浓度"、"识别黑臭水体"、"提取耕地范围"；'
    "检测需求即使表述随意（如\"帮我看看这水质\"）也归 parse；\n"
    '- "kb"：询问本遥感平台项目相关内容：工作流/流程节点、平台功能、使用步骤、当前进度、算法说明、接口用法；\n'
    '- "direct"：寒暄、闲聊、通用常识等不需要检索即可直接回答的问题，例如"你好"、"1+1等于几"；\n'
    '- "search"：需要外部实时信息才能准确回答的问题（最新新闻、实时数据、事件进展、未知具体事实），'
    "例如\"最近的洪涝灾害新闻\"。\n"
    "注意：询问系统功能/流程类一律归 kb，不属于 direct。"
)


def classify_intent(message, module=None):
    """返回 (intent, notice)。intent ∈ parse/kb/direct/search；notice 为降级告知或 None。

    失败兜底为 parse（保住参数解析主功能），但必须携带 notice 告知用户降级发生。
    """
    prompt = _SYSTEM_PROMPT
    if module:
        prompt += f"\n用户当前已锁定算法模块：{module}。若消息是检测需求，优先归 parse。"
    try:
        msg = chat_completion(
            [
                {"role": "system", "content": prompt},
                {"role": "user", "content": message},
            ],
            temperature=0.0,
            max_tokens=64,
        )
        content = msg.get("content") or ""
        parsed = _extract_json(content)
        intent = parsed.get("intent") if isinstance(parsed, dict) else None
        if intent in VALID_INTENTS:
            return intent, None
        logger.warning("意图分类输出无法识别：%r", content[:100])
        return "parse", "意图识别暂不可用，本次已按参数解析处理"
    except Exception as exc:  # noqa: BLE001 —— LlmUnconfigured/LlmError/解析异常统一兜底
        logger.warning("意图分类调用失败，回退参数解析：%s", exc)
        return "parse", f"意图识别暂不可用（{exc}），本次已按参数解析处理"
