"""Lead 编排工具集（plan §8.2/§8.6）：delegate_to_agent + request_user_confirm。

分层规则（plan §2）：`tools/` 禁止反向依赖 `agents/`。因此：

- `delegate_to_agent` 的委派执行（查参照面 -> 调子 agent run -> 记 agent_trace）
  在 Lead 侧实现（`agents/llm_param/orchestrate.py`），经构造注入 `executor`；
  子 agent 目录（name/description/requires_approval）同样由装配方从 AGENTS 注册表
  派生后注入，本文件不 import 任何 agents 模块；
- `request_user_confirm` 为**通用挂起工具**：不属于任何子 agent 私有工具集，
  `allowed_agents` 由装配方传入（当前全量 llm_param+vlm_vector）；其 `run` 永不真正
  执行——`BaseAgent.run_tool_loop` 识别该工具名即走 `confirm_handler` 挂起路径
  （plan §8.4），run 兜底返回占位（正常编排下不可达）。
"""
import logging

from .base import Tool

logger = logging.getLogger(__name__)

# 通用挂起工具名（BaseAgent.run_tool_loop 按此识别，不进 handle_tool_calls 分发）
CONFIRM_TOOL_NAME = "request_user_confirm"


class DelegateToAgentTool(Tool):
    """Lead 把一个子任务委派给指定子智能体执行（plan §8.1）。"""

    name = "delegate_to_agent"
    allowed_agents = ("llm_param",)

    def __init__(self, executor, agents_catalog=None):
        # executor(args, ctx) -> dict：Lead 侧实现（真正的委派 + agent_trace）；
        # agents_catalog：[{name, description, requires_approval}]，由 Lead 装配时从
        # AGENTS 注册表派生注入（enum 仅含可委派的子 agent，不含 Lead 自身）。
        self._executor = executor
        catalog = list(agents_catalog or [])
        self._agent_names = [a["name"] for a in catalog]
        super().__init__(
            name=self.name,
            description=(
                "把一个子任务委派给指定子智能体执行并等待其完成，返回该智能体的执行结果。"
                "委派 inputs 须携带该智能体所需的全部入参（如 module/province/area_name）。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "agent": {
                        "type": "string",
                        "enum": self._agent_names,
                        "description": "目标子智能体名",
                    },
                    "task": {
                        "type": "string",
                        "description": "子任务简述（如：参照矢量面精修）",
                    },
                    "inputs": {
                        "type": "object",
                        "description": "委派输入（模块/区域等），按目标智能体要求提供",
                    },
                },
                "required": ["agent", "task"],
            },
            allowed_agents=self.allowed_agents,
        )

    def run(self, args, ctx):
        agent_name = args.get("agent")
        if agent_name not in self._agent_names:
            return {"error": f"不可委派的智能体 {agent_name}（可选：{self._agent_names}）"}
        return self._executor(args, ctx)


class RequestUserConfirmTool(Tool):
    """执行循环中向用户发起确认点（plan §8.4 挂起-恢复）。

    声明仅：由 BaseAgent.run_tool_loop 拦截 -> confirm_handler 挂起等用户答复 ->
    答复以 tool_result 回灌子 agent 上下文继续循环。无 confirm_handler 时编排方
    不应把本工具加入 build_tools（子 agent 看不到它）。
    """

    name = CONFIRM_TOOL_NAME

    def __init__(self, allowed_agents):
        super().__init__(
            name=self.name,
            description=(
                "当对当前操作结果不确定、需要用户裁决时调用：向用户提问并等待答复，"
                "用户答复（确认/否认/补充说明）会作为工具结果返回。"
                "仅在你确实无法自主判断时使用，不要滥用。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "question": {
                        "type": "string",
                        "description": "要向用户确认的问题（一句话，中文）",
                    },
                    "options": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "可选项（如 [\"接受当前结果\", \"放弃修改\"]），可选",
                    },
                },
                "required": ["question"],
            },
            allowed_agents=tuple(allowed_agents),
        )

    def run(self, args, ctx):  # pragma: no cover - 编排层拦截，正常不可达
        logger.warning("request_user_confirm 被直接执行（编排层未拦截），返回占位")
        return {"ok": True, "note": "当前会话不支持交互确认，默认通过"}
