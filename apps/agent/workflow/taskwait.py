"""任务终态轮询（docs/WorkflowTool工作流工具方案.md §5.3 review 节点从属机制）。

`poll_task_until_terminal(task_id, ...)`：轮询 TaskResult 到**终态
（非 pending/processing）**，供 runtime 的 review 节点同步等待算法出结果后再审核。

- 每轮先 `cancel_check()`（LlmCancelled 上抛不被吞，用户停止即中断等待）；
- 轮询间隔从 `WORKFLOW_TASK_POLL_INTERVAL_MIN`（默认 2s）指数退避至
  `WORKFLOW_TASK_POLL_INTERVAL_MAX`（默认 10s）；
- 超时 `WORKFLOW_TASK_WAIT_TIMEOUT`（默认 600s）→ 返回 None（调用方降级，不阻断）。
"""
import logging
import time

from apps.agent.util.llm_client import LlmCancelled

logger = logging.getLogger(__name__)

# 非终态（继续轮询）：算法任务创建后先 queued/pending/processing
_ACTIVE_STATUSES = frozenset({"pending", "processing"})


def poll_task_until_terminal(task_id, *, cancel_check=None,
                             timeout=600, interval_min=2, interval_max=10):
    """轮询任务到终态；返回终态 TaskResult，超时/任务不存在返回 None。

    - cancel_check 每轮调用（可为 None）；命中抛 LlmCancelled；
    - interval 指数退避：min * 2^min(attempt,3)，封顶 interval_max。
    """
    from apps.foundation.models import TaskResult

    started = time.time()
    attempt = 0
    while True:
        if cancel_check is not None and cancel_check():
            raise LlmCancelled("用户已停止等待算法任务")
        task = None
        try:
            task = TaskResult.objects.filter(id=task_id).first()
        except Exception:  # noqa: BLE001 —— 查询异常按未到终态处理，继续轮询
            logger.warning("taskwait 查询失败（继续轮询）: task=%s", task_id)
        if task is None:
            logger.info("taskwait 任务不存在（视为终态缺失）: task=%s", task_id)
            return None
        if task.status not in _ACTIVE_STATUSES:
            return task
        if time.time() - started > float(timeout):
            logger.warning("taskwait 等待超时: task=%s（%.0fs）", task_id, time.time() - started)
            return None
        delay = min(float(interval_min) * (2 ** min(attempt, 3)), float(interval_max))
        try:
            time.sleep(delay)
        except KeyboardInterrupt:  # pragma: no cover —— 进程退出
            return None
        attempt += 1


__all__ = ["poll_task_until_terminal"]