from django.db import models


class AtmosTraceResult(models.Model):
    task = models.ForeignKey("core.TaskResult", on_delete=models.CASCADE)
    geom = models.JSONField(default=dict, help_text="空间坐标 [lon, lat]")
    aod_value = models.FloatField(default=0.0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        app_label = "atmos_trace"
        db_table = "atmos_trace_result"

    def __str__(self):
        return f"AtmosTrace Task {self.task_id}"
