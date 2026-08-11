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

    def cleanup_expired(self, module, ttl_minutes=None):
        from .models import TaskResult
        ttl = ttl_minutes or settings.TEMP_TTL_MINUTES
        cutoff = timezone.now() - timezone.timedelta(minutes=ttl)
        for task in TaskResult.objects.filter(module=module, created_at__lt=cutoff):
            work_dir = self.get_work_dir(task.id)
            if work_dir.exists():
                shutil.rmtree(work_dir, ignore_errors=True)
            task.delete()
