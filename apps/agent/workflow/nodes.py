"""节点类型（docs/WorkflowTool工作流工具方案.md §2）：agent / task / confirm / review / report。

v1 顺序链式：节点输出写入运行时变量域 `vars[node_id]`，下游经模板引用
（`{"ref_agent": node_id}` 取整节点输出；`{"var": "node.field"}` 取点路径；
普通值原样透传，dict/list 递归解析）。

- `agent` 节点：委派子智能体（llm_param 单轮提取 / vlm_vector 精修 / planner 规划），
  `inputs` 模板化；
- `task` 节点：创建算法任务（`create_task_and_enqueue`），`params` 模板化；
- `confirm` 节点：经 Lead 弹窗向用户确认（`content_source` 组装弹窗 content，含
  refine_confirm 原面/精修面预览分支；拒绝带补充指令可**有界重跑** `retry_agent`
  节点；`on_reject` = degrade|skip|fail）；
- `review` / `report` 节点：同步复跑算法任务审核/报告（按 task_id 幂等复用信号链
  `run_task_review_impl` / `run_task_report_impl`，详见 runtime）；
- `if`：可选条件表达式（dotted path 真值，支持 "!expr" 取反），不满足则跳过该节点；
- `label`：可选中文展示名（计划卡/SSE 事件，缺省回退 agent 名或模块名）。

本模块只做**节点规格规范化与校验**（build_node + 跨节点引用校验在 compiler），
执行在 runtime.py。
"""
from dataclasses import dataclass, field

NODE_TYPE_AGENT = "agent"
NODE_TYPE_TASK = "task"
NODE_TYPE_CONFIRM = "confirm"
NODE_TYPE_REVIEW = "review"
NODE_TYPE_REPORT = "report"
NODE_TYPE_DECISION = "decision"
VALID_NODE_TYPES = frozenset({
    NODE_TYPE_AGENT, NODE_TYPE_TASK,
    NODE_TYPE_CONFIRM, NODE_TYPE_REVIEW, NODE_TYPE_REPORT,
    NODE_TYPE_DECISION,
})

# runtime 引用模板键（值 dict 恰好含该键时触发模板解析）
REF_AGENT_KEY = "ref_agent"
VAR_KEY = "var"


@dataclass
class BaseNode:
    id: str
    type: str = NODE_TYPE_AGENT
    if_: str = None  # 条件表达式；None/空 = 恒执行
    label: str = None  # 计划卡/SSE 中文展示名（缺省回退 agent 名/模块名）


@dataclass
class AgentNode(BaseNode):
    type: str = NODE_TYPE_AGENT
    agent: str = ""
    inputs: dict = field(default_factory=dict)


@dataclass
class TaskNode(BaseNode):
    type: str = NODE_TYPE_TASK
    module: str = None  # 可空：经 params.module / module_fallback 模板动态解析
    params: dict = field(default_factory=dict)


@dataclass
class ConfirmNode(BaseNode):
    type: str = NODE_TYPE_CONFIRM
    question_template: str = "请确认以下内容"
    choices: list = field(default_factory=lambda: ["确认继续", "取消"])
    on_reject: str = "degrade"  # degrade | skip | fail
    content_source: str = None  # 前置节点输出引用（refine 预览 → kind=refine_confirm）
    retry_agent: str = None     # 拒绝带 feedback 时有界重跑的 agent 节点 id
    retry_max: int = 2
    inputs: dict = field(default_factory=dict)


@dataclass
class ReviewNode(BaseNode):
    type: str = NODE_TYPE_REVIEW
    task_id_ref: str = "execute.task_id"
    auto_rerun: bool = True
    inputs: dict = field(default_factory=dict)


@dataclass
class ReportNode(BaseNode):
    type: str = NODE_TYPE_REPORT
    task_id_ref: str = "execute.task_id"
    task_brief_ref: str = None  # 可选：task_brief 来源点路径
    inputs: dict = field(default_factory=dict)


@dataclass
class DecisionNode(BaseNode):
    """Lead 决策门节点：读取 `after` 前驱节点输出 → Lead 决定 continue/retry/user/abort。

    - after：要决策的前驱节点 id（= vars[after]，与 review/report 的 task_id_ref 同模式）；
    - targets：Lead 可回退重跑的前驱节点 id 候选（从中选 retry.target）；
    - max_retry：本门循环预算（重跑次数上限，超界强制 abort 防死循环）；
    - questions：前端展示的决策问题候选（可选，缺省通用问句）。
    """

    type: str = NODE_TYPE_DECISION
    after: str = None
    targets: list = field(default_factory=list)
    max_retry: int = 3
    questions: list = field(default_factory=list)
    inputs: dict = field(default_factory=dict)


def build_node(spec: dict) -> BaseNode:
    """校验并规范化单个节点规格；非法抛 ValueError（compiler 校验入口）。"""
    spec = dict(spec or {})
    node_id = spec.get("id")
    if not node_id or not isinstance(node_id, str):
        raise ValueError("节点缺少合法的 id（非空字符串）")
    ntype = spec.get("type", NODE_TYPE_AGENT)
    common = {"id": node_id, "if_": spec.get("if"), "label": spec.get("label")}

    if ntype == NODE_TYPE_AGENT:
        agent = spec.get("agent")
        if not agent or not isinstance(agent, str):
            raise ValueError(f"节点 {node_id}: agent 节点缺少合法的 agent 字段")
        return AgentNode(agent=agent, inputs=dict(spec.get("inputs") or {}), **common)
    if ntype == NODE_TYPE_TASK:
        # module 可空：通用流水线 execute 节点经 params.module + module_fallback
        # 模板解析动态取模块（parse 锁定 / planner 缺省选），编译期不硬性要求
        module = spec.get("module")
        if module is not None and not isinstance(module, str):
            raise ValueError(f"节点 {node_id}: module 须为字符串")
        return TaskNode(module=module, params=dict(spec.get("params") or {}), **common)
    if ntype == NODE_TYPE_CONFIRM:
        question = spec.get("question_template")
        if question is not None and not isinstance(question, str):
            raise ValueError(f"节点 {node_id}: question_template 须为字符串")
        on_reject = str(spec.get("on_reject") or "degrade").lower()
        if on_reject not in ("degrade", "skip", "fail"):
            raise ValueError(f"节点 {node_id}: on_reject 非法（可选 degrade/skip/fail）")
        try:
            retry_max = int(spec.get("retry_max") or 2)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"节点 {node_id}: retry_max 须为整数") from exc
        if not isinstance(spec.get("choices") or [], (list, tuple)):
            raise ValueError(f"节点 {node_id}: choices 须为列表")
        return ConfirmNode(
            question_template=question or "请确认以下内容",
            choices=list(spec.get("choices") or ["确认继续", "取消"]),
            on_reject=on_reject,
            content_source=spec.get("content_source"),
            retry_agent=spec.get("retry_agent"),
            retry_max=max(0, retry_max),
            inputs=dict(spec.get("inputs") or {}),
            **common,
        )
    if ntype == NODE_TYPE_REVIEW:
        return ReviewNode(
            task_id_ref=spec.get("task_id_ref") or "execute.task_id",
            auto_rerun=bool(spec.get("auto_rerun", True)),
            inputs=dict(spec.get("inputs") or {}),
            **common,
        )
    if ntype == NODE_TYPE_REPORT:
        return ReportNode(
            task_id_ref=spec.get("task_id_ref") or "execute.task_id",
            task_brief_ref=spec.get("task_brief_ref"),
            inputs=dict(spec.get("inputs") or {}),
            **common,
        )
    if ntype == NODE_TYPE_DECISION:
        after = spec.get("after")
        if not after or not isinstance(after, str) or not after.strip():
            raise ValueError(f"节点 {node_id}: decision 节点缺少合法的 after 字段")
        targets = spec.get("targets") or []
        if not isinstance(targets, (list, tuple)):
            raise ValueError(f"节点 {node_id}: targets 须为列表")
        try:
            max_retry = max(0, int(spec.get("max_retry") or 3))
        except (TypeError, ValueError) as exc:
            raise ValueError(f"节点 {node_id}: max_retry 须为整数") from exc
        questions = spec.get("questions") or []
        if questions and not isinstance(questions, (list, tuple)):
            raise ValueError(f"节点 {node_id}: questions 须为列表")
        return DecisionNode(
            after=after.strip(),
            targets=list(targets),
            max_retry=max_retry,
            questions=list(questions),
            inputs=dict(spec.get("inputs") or {}),
            **common,
        )
    raise ValueError(
        f"节点 {node_id}: 未知节点类型 {ntype!r}（可选：{sorted(VALID_NODE_TYPES)}）"
    )


__all__ = [
    "NODE_TYPE_AGENT", "NODE_TYPE_TASK", "NODE_TYPE_CONFIRM",
    "NODE_TYPE_REVIEW", "NODE_TYPE_REPORT", "VALID_NODE_TYPES",
    "REF_AGENT_KEY", "VAR_KEY",
    "BaseNode", "AgentNode", "TaskNode", "ConfirmNode", "ReviewNode", "ReportNode",
    "DecisionNode", "build_node",
]