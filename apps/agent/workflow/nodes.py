"""节点类型（docs/WorkflowTool工作流工具方案.md §2）：agent / task 两种节点。

v1 顺序链式：节点输出写入运行时变量域 `vars[node_id]`，下游经模板引用
（`{"ref_agent": node_id}` 取整节点输出；`{"var": "node.field"}` 取点路径；
普通值原样透传，dict/list 递归解析）。

- `agent` 节点：委派子智能体（llm_param 单轮提取 / vlm_vector 精修 / planner 规划），
  `inputs` 模板化；
- `task` 节点：创建算法任务（`create_task_and_enqueue`），`params` 模板化；
- `if`：可选条件表达式（dotted path 真值，支持 "!expr" 取反），不满足则跳过该节点。

本模块只做**节点规格规范化与校验**（build_node），执行在 runtime.py。
"""
from dataclasses import dataclass, field

NODE_TYPE_AGENT = "agent"
NODE_TYPE_TASK = "task"
VALID_NODE_TYPES = frozenset({NODE_TYPE_AGENT, NODE_TYPE_TASK})

# runtime 引用模板键（值 dict 恰好含该键时触发模板解析）
REF_AGENT_KEY = "ref_agent"
VAR_KEY = "var"


@dataclass
class BaseNode:
    id: str
    if_: str = None  # 条件表达式；None/空 = 恒执行
    type: str = NODE_TYPE_AGENT


@dataclass
class AgentNode(BaseNode):
    type: str = NODE_TYPE_AGENT
    agent: str = ""
    inputs: dict = field(default_factory=dict)


@dataclass
class TaskNode(BaseNode):
    type: str = NODE_TYPE_TASK
    module: str = ""
    params: dict = field(default_factory=dict)


def build_node(spec: dict) -> BaseNode:
    """校验并规范化单个节点规格；非法抛 ValueError（compiler 校验入口）。"""
    spec = dict(spec or {})
    node_id = spec.get("id")
    if not node_id or not isinstance(node_id, str):
        raise ValueError("节点缺少合法的 id（非空字符串）")
    ntype = spec.get("type")
    if ntype == NODE_TYPE_AGENT:
        agent = spec.get("agent")
        if not agent or not isinstance(agent, str):
            raise ValueError(f"节点 {node_id}: agent 节点缺少合法的 agent 字段")
        return AgentNode(
            id=node_id, agent=agent,
            inputs=dict(spec.get("inputs") or {}),
            if_=spec.get("if"),
        )
    if ntype == NODE_TYPE_TASK:
        module = spec.get("module")
        if not module or not isinstance(module, str):
            raise ValueError(f"节点 {node_id}: task 节点缺少合法的 module 字段")
        return TaskNode(
            id=node_id, module=module,
            params=dict(spec.get("params") or {}),
            if_=spec.get("if"),
        )
    raise ValueError(
        f"节点 {node_id}: 未知节点类型 {ntype!r}（可选：{sorted(VALID_NODE_TYPES)}）"
    )


__all__ = [
    "NODE_TYPE_AGENT", "NODE_TYPE_TASK", "VALID_NODE_TYPES",
    "REF_AGENT_KEY", "VAR_KEY", "BaseNode", "AgentNode", "TaskNode", "build_node",
]
