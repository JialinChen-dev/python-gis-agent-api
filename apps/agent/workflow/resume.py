"""resume_from_run_id 恢复 + cache hit 判定（docs/WorkflowTool工作流工具方案.md §4/§5 ⑥）。

- `load_for_resume(run_id, conversation_id)`：校验 journal 存在、workflow 已注册且
  conversation 一致（防串用）→ 返回 (state, workflow)；
- `mark_queued(run_id, conversation_id, inputs_override=None)`：resume 前登记排队态
  （可覆写 inputs——影响后续步骤哈希，未执行步骤按新 inputs 计算）；
- 步骤哈希缓存命中判定在 `runtime.run_workflow(resume_steps=...)`：同 id+hash 且
  journal 结果在 → cache hit（未改步骤近乎免费复用）。

断连恢复路径：前端带 workflow_run_id 重发 /stream → load_for_resume → begin_exec
接管（stale/终态游标）→ _run_workflow_loop 以 journal steps 为 resume_steps 重跑。
"""
import logging

from . import journal, states

logger = logging.getLogger(__name__)


def load_for_resume(run_id: str, conversation_id):
    """按 run_id 恢复：返回 (state, workflow)；不可恢复返回 (None, None)。

    校验：journal 存在；workflow 仍在注册表（被下线 → 不可恢复）；conversation_id
    一致（防不同会话串用他人 run）。
    """
    state = journal.read_state(run_id)
    if state is None:
        return None, None
    if state.get("conversation_id") and state.get("conversation_id") != conversation_id:
        logger.warning("workflow resume 会话不一致被拒: run=%s", run_id)
        return None, None
    from . import get_workflow

    workflow = get_workflow(state.get("workflow_id"))
    if workflow is None:
        return None, None
    return state, workflow


def mark_queued(run_id: str, conversation_id, inputs_override=None) -> bool:
    """resume 前登记排队态（可覆写 inputs）；会话不一致/不存在返回 False。"""
    state = journal.read_state(run_id)
    if state is None:
        return False
    if state.get("conversation_id") and state.get("conversation_id") != conversation_id:
        return False
    state["status"] = states.QUEUED
    if inputs_override is not None:
        state["inputs"] = journal.sanitize_inputs(inputs_override)
    return journal.write_state(run_id, state)


__all__ = ["load_for_resume", "mark_queued"]
