from rest_framework import status
from rest_framework.decorators import action
from rest_framework.response import Response

from apps.api.v1.common.views import BaseViewSet
from apps.foundation.models import TaskResult
from .serializers import SeaEaProcessSerializer


class SeaEaViewSet(BaseViewSet):
    serializer_class = SeaEaProcessSerializer
    module_name = "sea_ea"

    @action(detail=False, methods=["post"])
    def process(self, request):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        task = TaskResult.objects.create(
            module=self.module_name,
            status=TaskResult.Status.PENDING,
            params={k: v for k, v in serializer.validated_data.items() if k not in ("input_files", "file_refs")},
        )

        saved_files = self._save_files(
            serializer.validated_data.get("input_files") or [],
            task.id,
            serializer.validated_data.get("file_refs") or [],
        )
        task.input_files = saved_files
        task.save(update_fields=["input_files"])

        task = self._resolve_effective_bbox(task, saved_files)

        try:
            from apps.services.sea_ea.tasks import sea_ea_task
            sea_ea_task.delay(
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
