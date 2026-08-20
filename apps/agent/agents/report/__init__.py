"""report agent 子包：注册 3 个报告工具 + ReportAgent 单例（plan §13.8）。

工具为机械执行（素材装载 / 报告落库 / 历史对比），prompt 与知识卡由本包 `prompts.py`/
`knowledge_cards.py` 提供（ReportAgent 直接调用，tools 禁反向依赖 agents）。

`model = settings.REPORT_MODEL`（property 惰性读取，未设回退 LLM_MODEL）。
"""
from ...tools import register_tool
from ...tools.report_tools import (
    LoadResultSummaryTool,
    RetrieveHistoryTool,
    SaveReportTool,
)
from .. import register_agent
from .agent import ReportAgent


for _t in (
    LoadResultSummaryTool(),
    SaveReportTool(),
    RetrieveHistoryTool(),
):
    register_tool(_t)

report_agent = ReportAgent()
register_agent(report_agent)