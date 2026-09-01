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
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser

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

    def _process_params_and_attachments(self, validated_data):
        """把 validated_data 拆分为 (params, attachments)（模块可覆写）。

        params：入 task.params 的算法参数；attachments：{字段名: UploadedFile}
        附属文件（如 black_water.water_shp），由任务工厂统一落盘到任务 uploads
        目录并把路径注入 params[字段名]。
        """
        params = {
            k: v for k, v in validated_data.items()
            if k not in ("input_files", "file_refs")
        }
        return params, {}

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

        params, attachments = self._process_params_and_attachments(serializer.validated_data)
        try:
            task_id = create_task_and_enqueue(
                module_name=self.get_module_name(),
                params=params,
                input_files=serializer.validated_data.get("input_files") or [],
                file_refs=serializer.validated_data.get("file_refs") or [],
                attachments=attachments,
            )
        except Exception as exc:  # noqa: BLE001 —— 保存/入队失败：任务已置 FAILED，向调用方明确报错
            logger.exception("process(%s) 任务创建/入队失败", self.get_module_name())
            return Response({
                "error": f"任务提交失败：{exc}",
                "status_code": status.HTTP_503_SERVICE_UNAVAILABLE,
            }, status=status.HTTP_503_SERVICE_UNAVAILABLE)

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
        if task.status not in (
            TaskResult.Status.SUCCESS,
            TaskResult.Status.REVIEWED,
            TaskResult.Status.PENDING_REVIEW,
        ):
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
        from apps.foundation.geo.raster import render_thumbnail, tif_bounds_4326
        # ?bounds=1 → 返回该输入文件的 4326 地理范围（[minlon,minlat,maxlon,maxlat]）+ 像素尺寸，
        # 供前端 ResultViewer 把 bbox/精修面叠加到任务缩略图上（无需依赖上传时 __preview 的 bounds）。
        if request.query_params.get("bounds") == "1":
            import rasterio
            with rasterio.open(file_path) as s:
                tw, th = s.width, s.height
            return Response({
                "bounds": tif_bounds_4326(str(file_path)),
                "width": tw,
                "height": th,
            })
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

    @action(
        detail=False, methods=["post"], url_path=r"tasks/(?P<task_id>\d+)/review",
        parser_classes=[JSONParser, MultiPartParser, FormParser],
    )
    def task_review(self, request, task_id=None):
        """人工复核（plan §10.9）：POST /api/v1/{module}/tasks/{id}/review。

        decision=approve → REVIEWED（接受结果）；decision=reject → REJECTED，
        附 corrected_params（修正参数，过模块 schema 校验）→ **同任务重新入队**
        （§10.9 新语义：无子任务、无 parent 链，修正参数更新同一任务 params 并
        PENDING 重新排队执行，任务 id 不变；返回 rerun_task_id=原任务 id）。
        """
        from .serializers import TaskHumanReviewSerializer

        task = get_object_or_404(TaskResult, id=task_id, module=self.get_module_name())
        if task.status not in (
            TaskResult.Status.PENDING_REVIEW,
            TaskResult.Status.SUCCESS,
            TaskResult.Status.REVIEWED,
        ):
            return Response(
                {"error": f"任务状态 {task.status} 不可人工复核",
                 "status_code": status.HTTP_400_BAD_REQUEST},
                status=status.HTTP_400_BAD_REQUEST,
            )
        serializer = TaskHumanReviewSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        decision = data["decision"]
        feedback = data.get("feedback") or ""
        review_data = dict(task.review_data or {})
        review_data["human_decision"] = {"decision": decision, "feedback": feedback}

        if decision == "approve":
            task.status = TaskResult.Status.REVIEWED
            task.review_data = review_data
            # 显式持久化状态（add_stage_event 的 update_fields 不含 status）
            task.save(update_fields=["status", "review_data"])
            task.add_stage_event(
                "review", "人工复核通过" + (f"：{feedback}" if feedback else ""), agent="review",
            )
            return Response(task.to_dict(request=request))

        # reject：驳回（可附修正参数重跑）
        task.status = TaskResult.Status.REJECTED
        task.review_data = review_data
        task.save(update_fields=["status", "review_data"])
        task.add_stage_event(
            "review", "人工复核驳回" + (f"：{feedback}" if feedback else ""), agent="review",
        )
        rerun_task = None
        corrected = data.get("corrected_params")
        if corrected:
            from apps.agent.tasks.review import human_rerun

            # 新语义（§10.9/P6）：同任务重新入队（无子任务、无 parent 链），
            # human_rerun 返回 (task, errors) —— task 即修正参数重入队后的同一任务。
            rerun_task, errors = human_rerun(task, corrected)
            if rerun_task is not None:
                task.review_data["rerun_same_task"] = True
                task.add_stage_event(
                    "review", "已按修正参数同任务重新入队重跑（任务 id 不变）", agent="review",
                )
            else:
                task.review_data["rerun_error"] = errors
                task.add_stage_event("review", f"修正值重跑失败：{errors}", agent="review")
            task.save(update_fields=["review_data"])
        result = task.to_dict(request=request)
        if rerun_task is not None:
            # 同任务重入队：id 不变，前端按原任务刷新状态（PENDING 重新排队执行）
            result["rerun_task_id"] = rerun_task.id
        return Response(result)

    @action(detail=False, methods=["get"], url_path=r"tasks/(?P<task_id>\d+)/review_evidence")
    def review_evidence(self, request, task_id=None):
        """审核证据图（UX7）：原图 + 结果面叠加渲染（现渲染不落库），人工复核弹窗展示。"""
        import base64 as _b64

        task = get_object_or_404(TaskResult, id=task_id, module=self.get_module_name())
        from apps.agent.tools.review_tools import _first_tif, _load_result_polygons
        from apps.foundation.geo.raster import render_overlay_polygon, render_thumbnail

        tif = _first_tif(task.input_files)
        if not tif:
            return Response(
                {"error": "任务无输入影像，无法生成证据图", "status_code": status.HTTP_400_BAD_REQUEST},
                status=status.HTTP_400_BAD_REQUEST,
            )
        max_side = getattr(settings, "REVIEW_VLM_MAX_SIDE", 1024)
        jpeg = None
        try:
            polys = _load_result_polygons(task.result_files)
            if polys:
                jpeg = render_overlay_polygon(tif, polys, max_dim=max_side)
            else:
                jpeg = render_thumbnail(tif, max_dim=max_side)
        except Exception:  # noqa: BLE001 —— 渲染失败返回 400，不阻断
            jpeg = None
        if not jpeg:
            return Response(
                {"error": "无法生成证据图", "status_code": status.HTTP_400_BAD_REQUEST},
                status=status.HTTP_400_BAD_REQUEST,
            )
        return Response({"image": f"data:image/jpeg;base64,{_b64.b64encode(jpeg).decode()}"})

    @action(detail=False, methods=["post"])
    def cleanup(self, request):
        from apps.foundation.storage import FileStorage

        cutoff = timezone.now() - timezone.timedelta(minutes=settings.TEMP_TTL_MINUTES)
        deleted_count = TaskResult.objects.filter(
            module=self.get_module_name(), created_at__lt=cutoff
        ).count()
        storage = FileStorage()
        for task in TaskResult.objects.filter(module=self.get_module_name(), created_at__lt=cutoff):
            # 统一清理 uploads/work/results 全部磁盘产物（与 cleanup_expired 同一实现）
            storage.purge_task_dirs(task.id)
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
        # WorkflowTool journal 按 WORKFLOW_JOURNAL_TTL 清理（失败不阻断任务清理）
        try:
            from apps.agent.workflow.journal import cleanup_expired_journals

            cleanup_expired_journals()
        except Exception:  # noqa: BLE001 —— journal 清理失败不影响 cleanup 主流程
            logger.warning("workflow journal 清理失败", exc_info=True)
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
