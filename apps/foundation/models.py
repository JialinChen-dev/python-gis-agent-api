import base64
import json
import os
from pathlib import Path

from django.db import models
from django.utils import timezone


class TaskResult(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending"
        PROCESSING = "processing"
        SUCCESS = "success"
        FAILED = "failed"
        # 审核状态机（plan §10）：SUCCESS → 自动入队审核 → 通过 REVIEWED /
        # 需人工 PENDING_REVIEW / 驳回 REJECTED；重跑子任务保留 SUCCESS + refine_rounds+1
        PENDING_REVIEW = "pending_review"
        REVIEWED = "reviewed"
        REJECTED = "rejected"

    # 终态集合（信号/审核控制器判停用）
    REVIEW_TERMINAL_STATUSES = {"reviewed", "rejected", "pending_review"}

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
    stage = models.CharField(max_length=32, blank=True, default="", help_text="当前阶段 key（如 queued/algorithm/review/done/failed）")
    progress = models.PositiveSmallIntegerField(default=0, help_text="任务进度 0~100")
    stage_log = models.JSONField(default=list, blank=True, help_text="阶段事件列表 [{ts, stage, progress, message}]")
    # ---- 审核-反思-重跑闭环（plan §10）----
    refine_rounds = models.PositiveSmallIntegerField(
        default=0, db_index=True,
        help_text="重跑轮数（0=原始任务；子任务 = 父任务 +1），上限 REVIEW_MAX_ROUNDS",
    )
    parent_task_id = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.SET_NULL, db_index=True,
        related_name="refine_children", help_text="重跑链父任务（审核闭环链接，旧结果保留）",
    )
    review_data = models.JSONField(
        default=dict, blank=True,
        help_text="审核结论与建议协议（§10.5）：{round, verdict, triggers, suggestions, convergence, degraded, reason}",
    )

    class Meta:
        db_table = "task_result"
        indexes = [
            models.Index(fields=["module", "status"]),
            models.Index(fields=["module", "created_at"]),
        ]

    def to_dict(self, request=None):
        # 终态可交付：SUCCESS / REVIEWED（审核通过/达标接受）/ PENDING_REVIEW（转人工待定夺，
        # v4：结果已产出，须带出 result_data.report 供人工复核与报告弹窗展示，不再直接收尾）
        # 都返回结果文件与数据；其余（pending/rejected/failed）不暴露产物（防读到旧/未成形数据）。
        deliverable = self.status in (
            self.Status.SUCCESS, self.Status.REVIEWED, self.Status.PENDING_REVIEW,
        )
        d = {
            "task_id": self.id,
            "module": self.module,
            "status": self.status,
            # 对外只回文件名（不暴露服务器绝对路径与部署目录结构）；服务端内部
            # （preview/download/审核证据）均按文件名匹配或直接持有完整路径。
            "input_files": [
                Path(p).name if isinstance(p, str) else p
                for p in (self.input_files or [])
            ],
            "result_files": self.result_files if deliverable else {},
            "result_data": self.result_data if deliverable else {},
            "error_message": self.error_message,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "completed_at": self.completed_at.isoformat() if self.completed_at else None,
            "stage": self.stage or "",
            "progress": self.progress or 0,
            "stage_log": self.stage_log or [],
            # 审核-反思-重跑闭环（plan §10）：前端展示轮次/重跑链/审核结论
            "refine_rounds": self.refine_rounds or 0,
            "parent_task_id": self.parent_task_id_id,
            "review_data": self.review_data or {},
        }

        if deliverable and self.result_files:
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
                            from apps.foundation.geo.raster import render_thumbnail
                            jpeg = render_thumbnail(path, max_dim=1024)
                            if jpeg:
                                b64 = base64.b64encode(jpeg).decode()
                                render_data[key] = f"data:image/jpeg;base64,{b64}"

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

    def add_stage_event(self, stage, message="", *, agent=None, tool=None,
                        fallback_used=None, latency_ms=None, progress=None):
        """追加一条阶段事件（审计，§10.6/§11.3）。

        扩展键 agent/tool/fallback_used/latency_ms（向后兼容，旧前端只读
        ts/stage/progress/message）；供审核闭环与子 agent 执行记录全轨迹可回放。
        """
        if progress is not None:
            self.progress = max(0, min(100, int(progress)))
        log = list(self.stage_log or [])
        entry = {
            "ts": timezone.now().isoformat(),
            "stage": stage,
            "progress": self.progress,
            "message": message or "",
        }
        if agent:
            entry["agent"] = agent
        if tool:
            entry["tool"] = tool
        if fallback_used is not None:
            entry["fallback_used"] = bool(fallback_used)
        if latency_ms is not None:
            entry["latency_ms"] = round(float(latency_ms), 1)
        log.append(entry)
        self.stage_log = log
        self.stage = stage
        self.save(update_fields=["stage", "progress", "stage_log"])
        return self

    def get_result_path(self, filename):
        from django.conf import settings
        return Path(settings.MEDIA_ROOT) / "results" / str(self.id) / filename
