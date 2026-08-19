"""llm_param/rag.py —— 兼容 re-export 垫层（§12 capability 迁移）。

知识库检索实现已随 Lead 迁移至 `agents/lead/rag.py`（git mv，内容不变）；llm_param
收编为单轮参数提取器后不再承担 kb 分支，但旧 import（`llm_param.agent.RAG`）仍保留此
垫层以免破坏既存引用。
"""
from ..lead import rag  # noqa: F401
from ..lead.rag import (  # noqa: F401
    EmbeddingUnavailable,
    KnowledgeBase,
    chunk_markdown,
    embed_texts,
    embedding_endpoint,
    get_knowledge_base,
)