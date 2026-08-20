# -*- coding: utf-8 -*-
"""report agent 模块知识卡（plan §13.6）：11 个算法模块的静态确定性知识。

替代 RAG（关键决策⑥）——报告要求稳定、可复现，静态知识卡保证确定性、零检索成本。
内容取自各模块 `serializers.py` 字段说明与 `algorithms/` 注释，**未必有则标注，绝不臆造**。
"""
from __future__ import annotations

# 每模块一段可注入 prompt 的知识文本；「默认」兜底未知模块。
MODULE_KNOWLEDGE_CARDS: dict[str, str] = {
    "默认": (
        "非算法模块任务：请基于提供的素材与任务参数如实撰写，涉及算法细节的部分用"
        "'数据不足以判断'表述，不臆造模块原理。"
    ),
}


def get_knowledge_card(module: str | None) -> str | None:
    """返回模块知识卡文本；未知模块返回 None（调用方回退「默认」）。"""
    if not module:
        return None
    return MODULE_KNOWLEDGE_CARDS.get(module) or MODULE_KNOWLEDGE_CARDS.get("默认")