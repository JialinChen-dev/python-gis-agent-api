import base64
import json
import os
import subprocess
from pathlib import Path

from django.db import models
from django.utils import timezone


class TaskResult(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending"
        PROCESSING = "processing"
        SUCCESS = "success"
        FAILED = "failed"

    id = models.BigAutoField(primary_key=True)
    module = models.CharField(max_length=64, db_index=True)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING, db_index=True)
    params = models.JSONField(default=dict)
    input_files = models.JSONField(default=list)
    result_files = models.JSONField(default=dict, blank=True)
    result_data = models.JSONField(default=dict, blank=True)
    error_message = models.TextField(blank=True)
    celery_task_id = models.CharField(max_length=64, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    started_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    # ---- 工作流阶段展示（由 Celery 任务在各阶段边界回写）----
    stage = models.CharField(max_length=32, blank=True, default="", help_text="当前阶段 key（如 queued/algorithm/done/failed）")
    progress = models.PositiveSmallIntegerField(default=0, help_text="任务进度 0~100")
    stage_log = models.JSONField(default=list, blank=True, help_text="阶段事件列表 [{ts, stage, progress, message}]")

    class Meta:
        db_table = "task_result"
        indexes = [
            models.Index(fields=["module", "status"]),
            models.Index(fields=["module", "created_at"]),
        ]

    def to_dict(self, request=None):
        d = {
            "task_id": self.id,
            "module": self.module,
            "status": self.status,
            "input_files": self.input_files or [],
            "result_files": self.result_files if self.status == self.Status.SUCCESS else {},
            "result_data": self.result_data if self.status == self.Status.SUCCESS else {},
            "error_message": self.error_message,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "completed_at": self.completed_at.isoformat() if self.completed_at else None,
            "stage": self.stage or "",
            "progress": self.progress or 0,
            "stage_log": self.stage_log or [],
        }

        if self.status == self.Status.SUCCESS and self.result_files:
            if request:
                d["result_files"] = {
                    k: request.build_absolute_uri(
                        f"/api/v1/{self.module}/tasks/{self.id}/download?file={k}"
                    )
                    for k in self.result_files
                }

            render_data = {}
            for key, path in self.result_files.items():
                if not isinstance(path, str) or not os.path.exists(path):
                    continue
                try:
                    if path.endswith(".geojson"):
                        with open(path, encoding="utf-8") as f:
                            render_data[key] = json.load(f)

                    elif path.endswith(".png"):
                        with open(path, "rb") as f:
                            b64 = base64.b64encode(f.read()).decode()
                            render_data[key] = f"data:image/png;base64,{b64}"

                    elif path.endswith((".tif", ".tiff")):
                        if os.path.getsize(path) < 50 * 1024 * 1024:
                            from osgeo import gdal
                            render_png = path + ".render.png"
                            ds = gdal.Translate(render_png, path, format="PNG", width=1024, height=0)
                            ds = None
                            if os.path.isfile(render_png):
                                with open(render_png, "rb") as f:
                                    png_data = f.read()
                                os.remove(render_png)
                                if png_data:
                                    b64 = base64.b64encode(png_data).decode()
                                    render_data[key] = f"data:image/png;base64,{b64}"

                    elif path.endswith(".shp"):
                        for ext in (".geojson", ".json"):
                            gj = path.replace(".shp", ext)
                            if os.path.exists(gj):
                                with open(gj, encoding="utf-8") as f:
                                    render_data[key] = json.load(f)
                                break
                except Exception:
                    pass

            if render_data:
                d["render_data"] = render_data

        return d

    def get_result_path(self, filename):
        from django.conf import settings
        return Path(settings.MEDIA_ROOT) / "results" / str(self.id) / filename
