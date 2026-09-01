import logging
from celery import shared_task
from django.utils import timezone
from apps.foundation.models import TaskResult
from apps.foundation.storage import FileStorage
from apps.foundation.tasks.execute import retry_or_fail, update_stage
from .algorithms.algorithm import run as run_algorithm

logger = logging.getLogger(__name__)


@shared_task(bind=True, max_retries=3, soft_time_limit=900)
def clip_connectfunc_task(self, task_id, input_files, params):
    task = TaskResult.objects.get(id=task_id)
    task.status = TaskResult.Status.PROCESSING
    task.celery_task_id = self.request.id
    task.save(update_fields=["status", "celery_task_id"])
    update_stage(task_id, "algorithm", 10, "算法执行开始")

    try:
        storage = FileStorage()
        work_dir = str(storage.get_work_dir(task_id))

        result = run_algorithm(
            tif_path=input_files[0],
            province=params.get("province"),
            work_dir=work_dir,
            bbox=params.get("bbox"),
            refine_vector=params.get("refine_vector"),
        )

        task.status = TaskResult.Status.SUCCESS
        task.result_files = {k: v for k, v in result.items() if k != "summary"}
        task.result_data = {"summary": result["summary"]} if "summary" in result else {}
        task.completed_at = timezone.now()
        task.save(update_fields=["result_files", "result_data", "status", "completed_at"])
        update_stage(task_id, "done", 100, "任务完成")

        callback_url = params.get("callback_url")
        if callback_url:
            # SSRF 防线：serializer 已校验，任务端兜底复验（拒绝内网/环回/元数据目标）；
            # 且只发送最小摘要（task_id/module/status 等），不回传服务器绝对路径与全量参数。
            from apps.foundation.netguard import validate_public_url

            try:
                validate_public_url(callback_url)
            except ValueError as e:
                logger.warning("callback_url 校验失败，跳过回调: %s, error=%s", callback_url, e)
            else:
                try:
                    import requests
                    digest = {
                        "task_id": task.id,
                        "module": task.module,
                        "status": task.status,
                        "stage": task.stage,
                        "progress": task.progress,
                        "result_files": list((task.result_files or {}).keys()),
                        "error_message": task.error_message,
                    }
                    requests.post(callback_url, json=digest, timeout=10)
                    logger.info("Callback success: %s", callback_url)
                except Exception as e:
                    logger.warning("Callback failed: %s, error=%s", callback_url, e)

    except Exception as exc:
        logger.exception("clip_connectfunc task %s failed", task_id)
        task.status = TaskResult.Status.FAILED
        task.error_message = str(exc)
        task.save(update_fields=["status", "error_message"])
        update_stage(task_id, "failed", 100, str(exc))
        retry_or_fail(self, exc, countdown=60)
