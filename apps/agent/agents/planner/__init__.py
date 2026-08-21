"""planner agent 子包：注册 6 个 plan 工具 + PlannerAgent 单例（plan §9.3/§9.7，§12.4 裁剪）。

工具为纯机械执行（感知 foundation），直接构造注册；`model = settings.PLANNER_MODEL`
（property 惰性读取，未设回退 LLM_MODEL）。仅 `PLANNER_ENABLED=true` 时注册
（总开关，§9.8），关闭则 Lead 无可委派 planner。

**§12.4 裁剪**：`execute_algorithm` 收归 Lead 直属（allowed_agents="lead"，由 lead 装配
注册），planner 只保留 6 个感知工具与规划职责，不再持有执行工具主路——
Lead 主循环执行阶段直接经注册表/execute_algorithm 建任务（§12.1）。
一图一策（§9.4 扩展）：perc 感知含影像质量（calc_image_quality）/ 区域统计
（calc_region_stats）/ 光谱指数分布（calc_flux_index）。
"""
from django.conf import settings

from ...tools import register_tool
from ...tools.plan_tools import (
    CalcFluxIndexTool,
    CalcHistogramTool,
    CalcImageQualityTool,
    CalcRegionStatsTool,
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
        CalcImageQualityTool(),
        CalcRegionStatsTool(),
        CalcFluxIndexTool(),
    ):
        register_tool(_t)

    planner_agent = PlannerAgent()
    register_agent(planner_agent)
