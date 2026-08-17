import inspect
import logging
from pathlib import Path
from importlib import import_module
from django.conf import settings
from django.utils import timezone
from celery import shared_task

logger = logging.getLogger(__name__)


def retry_or_fail(self, exc, countdown=60, max_retries=3):
    """非 eager 模式下抛出 Retry 交给 worker 重试；eager 模式下直接返回，避免 Retry 穿透调用方。"""
    if self.app.conf.task_always_eager:
        return
    try:
        raise self.retry(exc=exc, countdown=countdown, max_retries=max_retries)
    except self.MaxRetriesExceededError:
        logger.error("Task %s exceeded max retries", self.request.id)


def update_stage(task_id, stage, progress, message=None):
    """回写 TaskResult 的当前阶段与进度（工作流阶段展示用）。

    由通用 execute_algorithm 与各模块 task 在阶段边界调用：
    任务开始 → stage="algorithm", progress=10；成功 → "done"/100；失败 → "failed"。
    算法内部的更细粒度进度（Show_Progress 等）为后续增强，MVP 仅任务级。
    """
    from apps.foundation.models import TaskResult

    try:
        task = TaskResult.objects.get(id=task_id)
    except TaskResult.DoesNotExist:
        logger.warning("update_stage: TaskResult %s 不存在", task_id)
        return
    task.stage = stage
    task.progress = max(0, min(100, int(progress)))
    log = list(task.stage_log or [])
    log.append({
        "ts": timezone.now().isoformat(),
        "stage": stage,
        "progress": task.progress,
        "message": message or "",
    })
    task.stage_log = log
    task.save(update_fields=["stage", "progress", "stage_log"])


@shared_task(bind=True, max_retries=3)
def execute_algorithm(self, module_name, task_id, input_files, params):
    from apps.foundation.models import TaskResult

    task = TaskResult.objects.get(id=task_id)
    task.status = TaskResult.Status.PROCESSING
    task.started_at = timezone.now()
    task.celery_task_id = self.request.id
    task.error_message = ""
    task.save(update_fields=["status", "started_at", "celery_task_id", "error_message"])
    update_stage(task_id, "algorithm", 10, "算法执行开始")

    try:
        mod = import_module(f"apps.services.{module_name}.algorithms.algorithm")
        work_dir = Path(settings.MEDIA_ROOT) / "work" / str(task_id)
        work_dir.mkdir(parents=True, exist_ok=True)
        run_params = inspect.signature(mod.run).parameters
        extra = {
            k: v for k, v in params.items()
            if k in run_params and k not in ("input_paths", "bbox", "output_dir", "output_name")
        }
        result = mod.run(
            input_paths=input_files,
            bbox=params.get("bbox"),
            output_dir=str(work_dir),
            output_name=params.get("output_name"),
            **extra,
        )
        task.status = TaskResult.Status.SUCCESS
        task.result_files = result
        task.completed_at = timezone.now()
        task.save(update_fields=["status", "result_files", "completed_at"])
        update_stage(task_id, "done", 100, "任务完成")
    except Exception as exc:
        logger.exception(f"Task {task_id} failed")
        task.status = TaskResult.Status.FAILED
        task.error_message = str(exc)
        task.completed_at = timezone.now()
        task.save(update_fields=["status", "error_message", "completed_at"])
        update_stage(task_id, "failed", 100, str(exc))
        retry_or_fail(self, exc, countdown=30 * (self.request.retries + 1))
