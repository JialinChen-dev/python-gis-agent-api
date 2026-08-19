"""llm_param/orchestrate.py —— 兼容 re-export 垫层（§12 重构）。

编排引擎已整迁移至 `apps.agent.agents.lead.orchestrate`（真相源，含参 else gate §12.5 与
主循环 §12.6）；本文件只做 re-export，保持旧 import 路径不破坏（llm_param/agent.py、
tools/orchestrator_tools.py、stream_views.py、既有测试经 `llm_param.orchestrate.*` 引用）。
"""
from ..lead.orchestrate import (  # noqa: F401
    _orchestrator_chat,
    _orchestrator_model,
    _parse_decision_response,
    _resolve_ref_gdf,
    _run_parallel_delegation,
    _SUB_AGENT_NAMES,
    build_agents_catalog,
    delegate_to_agent_executor,
    execute_plan,
    generate_plan,
    generate_unified_reply,
    lead_decide,
    run_main_loop,
    param_gate,
)