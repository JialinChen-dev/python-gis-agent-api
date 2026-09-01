import shutil
from pathlib import Path
from django.conf import settings
from django.utils import timezone


class FileStorage:
    def __init__(self, base_dir=None):
        self.base_dir = Path(base_dir or settings.MEDIA_ROOT)

    def get_upload_dir(self, task_id):
        path = self.base_dir / "uploads" / str(task_id)
        path.mkdir(parents=True, exist_ok=True)
        return path

    def get_work_dir(self, task_id):
        path = self.base_dir / "work" / str(task_id)
        path.mkdir(parents=True, exist_ok=True)
        return path

    def get_result_dir(self, task_id):
        path = self.base_dir / "results" / str(task_id)
        path.mkdir(parents=True, exist_ok=True)
        return path

    def purge_task_dirs(self, task_id):
        """删除任务全部磁盘产物（uploads/work/results），返回删除的目录数。

        供 API cleanup 与 cleanup_expired 共用，杜绝「只删 work 留下
        uploads/results 孤儿目录」的资源泄露。
        """
        removed = 0
        for sub in ("uploads", "work", "results"):
            d = self.base_dir / sub / str(task_id)
            if d.exists():
                shutil.rmtree(d, ignore_errors=True)
                removed += 1
        return removed

    def cleanup_expired(self, module, ttl_minutes=None):
        from .models import TaskResult
        ttl = ttl_minutes or settings.TEMP_TTL_MINUTES
        cutoff = timezone.now() - timezone.timedelta(minutes=ttl)
        for task in TaskResult.objects.filter(module=module, created_at__lt=cutoff):
            self.purge_task_dirs(task.id)
            task.delete()
