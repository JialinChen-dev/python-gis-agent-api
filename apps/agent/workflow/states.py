"""Workflow 运行状态（docs/WorkflowTool工作流工具方案.md §2）。

运行级别（journal state.status）与步骤级别（state.steps[].status）共用取值：

- queued：start_workflow/resume_workflow 登记排队（未执行）；
- running：执行中（SSE 后台线程 runtime.run）；
- awaiting_confirm：确认点挂起中（子 agent request_user_confirm）；
- done：成功完成；cancelled：用户取消；failed：执行异常。

任何非法值 → 视为 unknown（绝不让坏状态崩掉读取方）。
"""

QUEUED = "queued"
RUNNING = "running"
AWAITING_CONFIRM = "awaiting_confirm"
DONE = "done"
CANCELLED = "cancelled"
FAILED = "failed"

VALID = frozenset({QUEUED, RUNNING, AWAITING_CONFIRM, DONE, CANCELLED, FAILED})
TERMINAL = frozenset({DONE, CANCELLED, FAILED})
ACTIVE = frozenset({QUEUED, RUNNING, AWAITING_CONFIRM})

# 步骤完成态（可参与 resume 缓存命中判定）
STEP_DONE = frozenset({DONE, "ok", "done"})
