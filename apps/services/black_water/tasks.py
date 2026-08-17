import logging
import os
import zipfile
from pathlib import Path
from django.conf import settings
from django.utils import timezone
from celery import shared_task
from apps.foundation.models import TaskResult
from apps.foundation.tasks.execute import retry_or_fail, update_stage

logger = logging.getLogger(__name__)


@shared_task(bind=True, max_retries=3, soft_time_limit=900)
def black_water_task(self, task_id, input_files, params):
    task = TaskResult.objects.get(id=task_id)
    task.status = TaskResult.Status.PROCESSING
    task.celery_task_id = self.request.id
    task.save(update_fields=["status", "celery_task_id"])
    update_stage(task_id, "algorithm", 10, "算法执行开始")

    work_dir = Path(settings.MEDIA_ROOT) / "work" / str(task_id)
    work_dir.mkdir(parents=True, exist_ok=True)

    try:
        water_shp = params.get("water_shp")
        actual_water_shp = None
        if water_shp and os.path.exists(water_shp):
            if water_shp.endswith(".zip"):
                extract_dir = work_dir / "water_extract"
                with zipfile.ZipFile(water_shp, "r") as zf:
                    zf.extractall(extract_dir)
                for f in os.listdir(extract_dir):
                    if f.endswith(".shp"):
                        actual_water_shp = str(extract_dir / f)
                        break
            else:
                actual_water_shp = water_shp

        from .algorithms.algorithm import run as run_algorithm
        result = run_algorithm(
            input_paths=input_files,
            bbox=params.get("bbox"),
            output_dir=str(work_dir),
            output_name=params.get("output_name"),
            water_shp=actual_water_shp,
        )

        task.status = TaskResult.Status.SUCCESS
        task.result_files = {k: v for k, v in result.items() if k != "mean"}
        task.result_data = {"mean": result["mean"]} if "mean" in result else {}
        task.completed_at = timezone.now()
        task.save(update_fields=["status", "result_files", "result_data", "completed_at"])
        update_stage(task_id, "done", 100, "任务完成")

    except Exception as exc:
        logger.exception(f"black_water task {task_id} failed")
        task.status = TaskResult.Status.FAILED
        task.error_message = str(exc)
        task.save(update_fields=["status", "error_message"])
        update_stage(task_id, "failed", 100, str(exc))
        retry_or_fail(self, exc, countdown=60)
