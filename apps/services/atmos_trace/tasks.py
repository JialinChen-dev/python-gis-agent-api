import logging
from celery import shared_task
from apps.foundation.models import TaskResult
from apps.foundation.tasks.execute import retry_or_fail, update_stage
from .algorithms.algorithm import run as run_algorithm

logger = logging.getLogger(__name__)


@shared_task(bind=True, max_retries=3, soft_time_limit=900)
def atmos_trace_task(self, task_id, input_files, params):
    task = TaskResult.objects.get(id=task_id)
    task.status = TaskResult.Status.PROCESSING
    task.celery_task_id = self.request.id
    task.save()
    update_stage(task_id, "algorithm", 10, "算法执行开始")

    try:
        result = run_algorithm(
            input_paths=input_files,
            bbox=params.get("bbox"),
            output_name=params.get("output_name"),
        )
        task.status = TaskResult.Status.SUCCESS
        task.result_files = result
        from django.utils import timezone
        task.completed_at = timezone.now()
        task.save()
        update_stage(task_id, "done", 100, "任务完成")
    except Exception as exc:
        logger.exception(f"atmos_trace task {task_id} failed")
        task.status = TaskResult.Status.FAILED
        task.error_message = str(exc)
        task.save()
        update_stage(task_id, "failed", 100, str(exc))
        retry_or_fail(self, exc, countdown=60)
