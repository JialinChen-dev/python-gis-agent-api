import logging
import shutil
from pathlib import Path
from django.conf import settings
from django.utils import timezone
from django.shortcuts import get_object_or_404
from rest_framework import viewsets, status
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.exceptions import ValidationError
from rest_framework.parsers import MultiPartParser, FormParser

from apps.foundation.models import TaskResult
from apps.foundation.tasks.task_factory import (
    coerce_bbox,
    create_task_and_enqueue,
    init_task_stage,
    resolve_effective_bbox,
    save_input_files,
)
from .serializers import sanitize_filename

logger = logging.getLogger(__name__)


def _init_task_stage(task):
    """任务创建时初始化阶段事件（委托 foundation.task_factory，模块 views 兼容入口）。"""
    init_task_stage(task)


class BaseViewSet(viewsets.GenericViewSet):
    serializer_class = None
    parser_classes = [MultiPartParser, FormParser]
    module_name = ""

    def get_module_name(self):
        return self.module_name or self.__class__.__module__.split(".")[-2]

    @action(detail=False, methods=["get"])
    def health(self, request):
        return Response({
            "status": "ok",
            "service": self.get_module_name(),
        })

    @action(detail=False, methods=["post"])
    def process(self, request):
        logger.info(
            "process(%s) FILES=%s POST=%s",
            self.get_module_name(),
            {k: [getattr(f, "name", None) for f in v] for k, v in request.FILES.lists()},
            {k: str(v)[:100] for k, v in request.POST.items()},
        )
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        params = {
            k: v for k, v in serializer.validated_data.items()
            if k not in ("input_files", "file_refs")
        }
        task_id = create_task_and_enqueue(
            module_name=self.get_module_name(),
            params=params,
            input_files=serializer.validated_data.get("input_files") or [],
            file_refs=serializer.validated_data.get("file_refs") or [],
        )

        return Response({
            "task_id": task_id,
            "status": "pending",
            "message": "任务已提交",
        }, status=status.HTTP_202_ACCEPTED)

    @action(detail=False, methods=["get"], url_path=r"tasks/(?P<task_id>\d+)")
    def task_status(self, request, task_id=None):
        task = get_object_or_404(TaskResult, id=task_id, module=self.get_module_name())
        return Response(task.to_dict(request=request))

    @action(detail=False, methods=["get"], url_path=r"tasks/(?P<task_id>\d+)/download")
    def download(self, request, task_id=None):
        task = get_object_or_404(TaskResult, id=task_id, module=self.get_module_name())
        if task.status != TaskResult.Status.SUCCESS:
            raise ValidationError("任务尚未完成")
        filename = request.query_params.get("file")
        if not filename:
            raise ValidationError("缺少 file 参数")
        if filename not in task.result_files:
            raise ValidationError("文件不存在于任务结果中")
        file_path = task.result_files[filename]
        if not isinstance(file_path, str) or not Path(file_path).exists():
            raise ValidationError("文件不存在或结果为非文件类型")
        from django.http import FileResponse
        return FileResponse(open(Path(file_path), "rb"), filename=Path(file_path).name)

    @action(detail=False, methods=["get"], url_path=r"tasks/(?P<task_id>\d+)/preview")
    def preview(self, request, task_id=None):
        task = get_object_or_404(TaskResult, id=task_id, module=self.get_module_name())
        filename = request.query_params.get("file")
        if not filename:
            raise ValidationError("缺少 file 参数")
        inputs = task.input_files or []
        if not isinstance(inputs, list):
            raise ValidationError("任务无输入文件记录")
        match = next((p for p in inputs if Path(p).name == filename), None)
        if not match:
            raise ValidationError("文件不属于该任务输入")
        file_path = Path(match)
        if not file_path.exists():
            raise ValidationError("输入文件不存在")
        from apps.foundation.geo.raster import render_thumbnail
        jpeg = render_thumbnail(str(file_path))
        if jpeg is None:
            raise ValidationError("无法生成缩略图")
        from django.http import HttpResponse
        return HttpResponse(jpeg, content_type="image/jpeg")

    @action(detail=False, methods=["post"], url_path="preview")
    def upload_preview(self, request):
        """上传单个 TIF → 降采样 JPEG data URL + 地理 bounds（供前端叠加渲染）。

        前端 ResultViewer 提交前预览调用（uploadPreview）：需影像 4326 范围 + 像素尺寸，
        才能把 bbox/精修矢量面叠加到影像上。返回 {url, bounds, width, height, ref}。
        """
        import base64 as _b64

        file = request.FILES.get("file")
        if file is None:
            raise ValidationError("缺少 file 字段")
        # 每请求独立子目录（uuid），finally 只清理本请求目录，避免并发请求互相删文件
        import uuid as _uuid
        upload_dir = Path(settings.MEDIA_ROOT) / "preview" / _uuid.uuid4().hex
        upload_dir.mkdir(parents=True, exist_ok=True)
        upload = upload_dir / sanitize_filename(file.name)
        try:
            with open(upload, "wb") as buf:
                for chunk in file.chunks(chunk_size=8 * 1024 * 1024):
                    buf.write(chunk)
            from apps.foundation.geo.raster import render_thumbnail, tif_bounds_4326
            jpeg = render_thumbnail(str(upload))
            if jpeg is None:
                raise ValidationError("无法生成预览缩略图")
            bounds = tif_bounds_4326(str(upload))
            if bounds is None:
                raise ValidationError("无法读取影像地理范围")
            import rasterio
            with rasterio.open(upload) as src:
                width, height = src.width, src.height
            # 成功时保留落盘文件：ref 供前端走 file_refs 免二次上传，process 通过 validate_file_refs
            # 校验后复制进任务 uploads 目录消费；过期预览文件由 cleanup 按 TTL 清理。
            return Response({
                "url": f"data:image/jpeg;base64,{_b64.b64encode(jpeg).decode()}",
                "bounds": bounds,  # [minlon, minlat, maxlon, maxlat]
                "width": width,
                "height": height,
                "ref": str(upload),
            })
        except Exception:
            shutil.rmtree(upload_dir, ignore_errors=True)
            raise

    @action(detail=False, methods=["post"])
    def cleanup(self, request):
        cutoff = timezone.now() - timezone.timedelta(minutes=settings.TEMP_TTL_MINUTES)
        deleted_count = TaskResult.objects.filter(
            module=self.get_module_name(), created_at__lt=cutoff
        ).count()
        for task in TaskResult.objects.filter(module=self.get_module_name(), created_at__lt=cutoff):
            work_dir = Path(settings.MEDIA_ROOT) / "work" / str(task.id)
            if work_dir.exists():
                shutil.rmtree(work_dir, ignore_errors=True)
            task.delete()
        # preview 落盘文件按同 TTL 清理（成功后保留供 file_refs 复用，未消费的过期即删）
        preview_root = Path(settings.MEDIA_ROOT) / "preview"
        if preview_root.exists():
            for d in preview_root.iterdir():
                try:
                    if d.is_dir() and d.stat().st_mtime < cutoff.timestamp():
                        shutil.rmtree(d, ignore_errors=True)
                except OSError:
                    continue
        return Response({"deleted": deleted_count})

    def _save_files(self, files, task_id, file_refs=None):
        """上传文件 + preview 落盘 ref 统一保存到任务 uploads 目录（委托 foundation）。

        file_refs 为服务端 MEDIA_ROOT/preview/ 下已落盘路径（serializer 已做目录安全校验），
        复制进任务目录使其与 input_files 统一生命周期；旧 preview 文件仍由 cleanup TTL 清理。
        兼容模块 views 的实例方法调用。
        """
        return save_input_files(files, task_id, file_refs)

    def _resolve_effective_bbox(self, task, saved_files):
        """bbox 缺省时，用首个输入 TIF 的地理矩形范围（4326 列表）作为有效 bbox（委托 foundation）。"""
        return resolve_effective_bbox(task, saved_files)

    @staticmethod
    def _coerce_bbox(raw):
        """把字符串或列表形式的 bbox 规整为 4 个浮点数列表；不合法返回 None（委托 foundation）。"""
        return coerce_bbox(raw)
