"""planner agent 子包：注册 4 个 plan 工具 + PlannerAgent 单例（plan §9.3/§9.7）。

工具为纯机械执行（感知 foundation / 建任务 task_factory），直接构造注册；
`model = settings.PLANNER_MODEL`（property 惰性读取，未设回退 LLM_MODEL）。
仅 `PLANNER_ENABLED=true` 时注册（总开关，§9.8），关闭则 Lead 无可委派 planner。
"""
from django.conf import settings

from ...tools import register_tool
from ...tools.plan_tools import (
    CalcHistogramTool,
    ExecuteAlgorithmTool,
    InspectMetadataTool,
    ListHistoricalTasksTool,
)
from .. import register_agent
from .agent import PlannerAgent

if getattr(settings, "PLANNER_ENABLED", True):
    # 先注册工具，再注册 agent（agent 装配时按权限过滤取工具）
    for _t in (
        InspectMetadataTool(),
        CalcHistogramTool(),
        ListHistoricalTasksTool(),
        ExecuteAlgorithmTool(),
    ):
        register_tool(_t)

    planner_agent = PlannerAgent()
    register_agent(planner_agent)
