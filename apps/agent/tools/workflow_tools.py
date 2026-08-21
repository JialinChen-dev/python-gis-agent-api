"""WorkflowTool 工作流工具声明（docs/WorkflowTool工作流工具方案.md §6）。

`allowed_agents=("lead",)`（Lead 直属工具）：**薄壳 + executor 构造注入**（同
DelegateToAgentTool 模式）——executor 在 Lead 侧实现（`agents/lead/orchestrate.py`
的 `start_workflow_executor` 等），本文件**不 import 任何 agents 模块**
（tools 禁反向依赖 agents 的分层规则）。

- `start_workflow(workflow_id, inputs)`：注册表白名单 + input_schema 校验 → journal
  登记 → 返回 `{run_id, status:"queued", conversation_id}`（轻量不阻塞，执行走 SSE）；
- `query_workflow(run_id)`：读 journal/execstate 状态摘要（Lead 感知阶段用）；
- `resume_workflow(run_id, inputs_override?)`：journal 恢复 + 步骤哈希缓存命中复用，
  返回排队状态（断连补跑入口）。

`cancel_workflow` 不加工具：复用现有 `POST /llm/cancel?scope=loop`。
"""
import logging

from .base import Tool

logger = logging.getLogger(__name__)


class StartWorkflowTool(Tool):
    """启动一条标准流水线（一次 tool_use 进入主循环，执行经 SSE 通道）。"""

    name = "start_workflow"
    allowed_agents = ("lead",)

    def __init__(self, executor, workflows=None):
        # executor(args, ctx) -> dict：Lead 侧实现（白名单+校验+journal 登记）；
        # workflows：[{id, name, description}]，由 Lead 装配时从 workflow_catalog 派生
        # 注入（enum 仅含已注册流水线，防模型伪造 workflow_id）。
        self._executor = executor
        self._workflow_ids = [w["id"] for w in (workflows or [])]
        super().__init__(
            name=self.name,
            description=(
                "启动一条标准工作流流水线并返回运行号（run_id）。"
                "流水线为代码层确定执行的固定编排（参数提取→参数确认→VLM 参照面精修→"
                "精修面确认→影像参数规划→算法执行→结果审核→生成报告，其中两处确认经弹窗"
                "征求用户意见），启动后系统会自动执行，执行进度经 SSE 通道推送。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "workflow_id": {
                        "type": "string",
                        "enum": self._workflow_ids,
                        "description": "标准流水线 ID",
                    },
                    "inputs": {
                        "type": "object",
                        "description": "流水线输入（按该流水线的 input_schema 提供，如 province/area_name/requirement/refine_enabled）",
                    },
                },
                "required": ["workflow_id"],
            },
            allowed_agents=self.allowed_agents,
        )

    def run(self, args, ctx):
        return self._executor(args, ctx)


class QueryWorkflowTool(Tool):
    """查询工作流运行状态摘要（Lead 感知阶段用，风格同 QueryTaskTool）。"""

    name = "query_workflow"
    allowed_agents = ("lead",)

    def __init__(self, executor):
        self._executor = executor
        super().__init__(
            name=self.name,
            description=(
                "查询指定工作流运行（run_id）的状态摘要：status/步骤进度/挂起确认点/"
                "执行游标状态。用户在对话中询问流水线进度时调用。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "run_id": {
                        "type": "string",
                        "description": "start_workflow 返回的 run_id",
                    },
                },
                "required": ["run_id"],
            },
            allowed_agents=self.allowed_agents,
        )

    def run(self, args, ctx):
        return self._executor(args, ctx)


class ResumeWorkflowTool(Tool):
    """恢复工作流运行（journal 磁盘持久化 + 步骤哈希缓存复用未改步骤）。"""

    name = "resume_workflow"
    allowed_agents = ("lead",)

    def __init__(self, executor):
        self._executor = executor
        super().__init__(
            name=self.name,
            description=(
                "恢复一条已登记但未完成（含中断/取消）的工作流运行：run_id 必须由"
                " start_workflow 在本会话返回。可选 inputs_override 覆写输入（改参数重跑），"
                "未改动的步骤按步骤哈希缓存复用，不重复执行。返回排队状态，执行经 SSE 通道。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "run_id": {
                        "type": "string",
                        "description": "start_workflow 返回的 run_id",
                    },
                    "inputs_override": {
                        "type": "object",
                        "description": "可选：覆写流水线输入（改参数重跑时提供）",
                    },
                },
                "required": ["run_id"],
            },
            allowed_agents=self.allowed_agents,
        )

    def run(self, args, ctx):
        return self._executor(args, ctx)


__all__ = ["StartWorkflowTool", "QueryWorkflowTool", "ResumeWorkflowTool"]
