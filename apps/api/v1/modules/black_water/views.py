from pathlib import Path
from django.conf import settings
from rest_framework import status
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.exceptions import ValidationError
from apps.api.v1.common.views import BaseViewSet, _init_task_stage
from apps.foundation.models import TaskResult
from apps.api.v1.common.serializers import sanitize_filename
from .serializers import BlackWaterProcessSerializer


class BlackWaterViewSet(BaseViewSet):
    serializer_class = BlackWaterProcessSerializer
    module_name = "black_water"

    @action(detail=False, methods=["post"])
    def process(self, request):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        task = TaskResult.objects.create(
            module=self.get_module_name(),
            status=TaskResult.Status.PENDING,
            params={k: v for k, v in serializer.validated_data.items() if k not in ("input_files", "water_shp")},
        )
        _init_task_stage(task)
        task.save(update_fields=["stage", "progress", "stage_log"])

        saved_files = self._save_files(
            serializer.validated_data.get("input_files") or [],
            task.id,
            serializer.validated_data.get("file_refs") or [],
        )
        task.input_files = saved_files

        water_shp_file = serializer.validated_data.get("water_shp")
        if water_shp_file:
            upload_dir = Path(settings.MEDIA_ROOT) / "uploads" / str(task.id)
            upload_dir.mkdir(parents=True, exist_ok=True)
            safe_name = sanitize_filename(water_shp_file.name)
            water_shp_path = (upload_dir / safe_name).resolve()
            if upload_dir.resolve() not in water_shp_path.parents:
                raise ValidationError("water_shp 文件名不合法")
            with open(water_shp_path, "wb") as buf:
                for chunk in water_shp_file.chunks():
                    buf.write(chunk)
            task.params["water_shp"] = str(water_shp_path)

        task.save(update_fields=["input_files", "params"])

        task = self._resolve_effective_bbox(task, saved_files)

        try:
            from apps.services.black_water.tasks import black_water_task
            black_water_task.delay(
                task_id=task.id,
                input_files=saved_files,
                params=task.params,
            )
        except Exception:
            import logging
            logger = logging.getLogger(__name__)
            logger.exception(f"Failed to enqueue task {task.id}")

        return Response({
            "task_id": task.id,
            "status": "pending",
            "message": "任务已提交",
        }, status=status.HTTP_202_ACCEPTED)
