import os
import logging
import traceback
from celery import shared_task
from django.utils import timezone
from apps.foundation.models import TaskResult
from apps.foundation.storage import FileStorage
from apps.foundation.tasks.execute import retry_or_fail, update_stage
from .algorithms.algorithm import run as run_algorithm

logger = logging.getLogger(__name__)


@shared_task(bind=True, max_retries=3, soft_time_limit=900)
def leg_ena_task(self, task_id, input_files, params):
    task = TaskResult.objects.get(id=task_id)
    task.status = TaskResult.Status.PROCESSING
    task.celery_task_id = self.request.id
    task.save(update_fields=["status", "celery_task_id"])
    update_stage(task_id, "algorithm", 10, "算法执行开始")

    try:
        storage = FileStorage()
        work_dir = str(storage.get_work_dir(task_id))

        result = run_algorithm(
            input_paths=input_files,
            bbox=params.get("bbox"),
            output_dir=work_dir,
            output_name=params.get("output_name"),
            province=params.get("province"),
            area_name=params.get("area_name"),
            min_polygon_area=params.get("min_polygon_area", 500),
        )

        if not result or not isinstance(result, dict):
            raise RuntimeError(f"算法返回结果为空: {result}")

        missing = [k for k, v in result.items() if not isinstance(v, str) or not os.path.exists(v)]
        if missing:
            raise RuntimeError(f"结果文件不存在: {missing}")

        task.result_files = result
        task.status = TaskResult.Status.SUCCESS
        task.completed_at = timezone.now()
        task.save(update_fields=["result_files", "status", "completed_at"])
        update_stage(task_id, "done", 100, "任务完成")

    except Exception as exc:
        logger.exception("leg_ena task %s failed", task_id)
        task.status = TaskResult.Status.FAILED
        tb = traceback.format_exc()
        task.error_message = f"{exc}\n\n{tb}"
        task.save(update_fields=["status", "error_message"])
        update_stage(task_id, "failed", 100, str(exc))
        retry_or_fail(self, exc, countdown=60)
