"""lead 主 Agent 子包：注册 LeadAgent 单例 + Lead 直属工具（plan §12.1/§12.4）。

§12 第 4 个 agent：与 planner/review 并列的子包，位于 `agents/` 同一层。

Lead 直属工具注册（§12.1，allowed_agents=("lead",)——仅供 Lead 主循环经注册表直接
调用，不经 BaseAgent.run_tool_loop 挂载）：
- `query_task`：查任务状态/结果/审核摘要（感知用，tools/lead_tools.py）;
- `http_request`：受限 HTTP 外呼（超时/体量限制 + SSRF 防线：仅公网目标，可选域名
  白名单 `LEAD_HTTP_ALLOWED_HOSTS`，写方法默认禁用 `LEAD_HTTP_ALLOW_WRITE`）；
- `execute_algorithm`：**§12.4 从 planner 收归 Lead**（定义保留在 tools/plan_tools.py，
  允许者改为 ("lead",)，此处由 Lead 装配注册）。

LeadAgent.tool_names 为空：Lead 的主循环用 `run_main_loop`（决策-执行-感知-收敛），
直属工具经 `get_tool(name)` 直接获取，不复用 BaseAgent 工具循环。
"""
from ...tools import register_tool
from ...tools.lead_tools import HttpRequestTool, QueryTaskTool
from ...tools.plan_tools import ExecuteAlgorithmTool
from ...tools.workflow_tools import (
    QueryWorkflowTool,
    ResumeWorkflowTool,
    StartWorkflowTool,
)
from ...workflow import workflow_catalog
from .. import register_agent
from .agent import LeadAgent
from .orchestrate import (
    query_workflow_executor,
    resume_workflow_executor,
    start_workflow_executor,
)

# 先注册工具，再注册 agent（agent 装配时按权限过滤取工具；Lead 实际不挂载工具循环）
for _t in (
    QueryTaskTool(),
    HttpRequestTool(),
    ExecuteAlgorithmTool(),
    # WorkflowTool 直属工具（docs/WorkflowTool工作流工具方案.md §6）：
    # executor 注入（orchestrate.py），workflow_id 枚举从注册表派生（防伪造）
    StartWorkflowTool(start_workflow_executor, workflows=workflow_catalog()),
    QueryWorkflowTool(query_workflow_executor),
    ResumeWorkflowTool(resume_workflow_executor),
):
    register_tool(_t)

lead_agent = LeadAgent()
register_agent(lead_agent)