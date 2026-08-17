import logging
import shutil
import uuid
from pathlib import Path

from django.conf import settings
from django.db.models import Count
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.response import Response

from apps.api.v1.common.pagination import StandardPagination
from apps.api.v1.common.serializers import sanitize_filename
from apps.api.v1.common.views import BaseViewSet

from apps.agent import bbox_agent, cancel
from apps.agent.context import run_manual_summary
from apps.agent.llm_client import LlmCancelled, LlmError, LlmUnconfigured
from apps.agent.models import Conversation
from apps.agent.precheck import run_precheck
from .serializers import (
    CancelRequestSerializer,
    ConversationDetailSerializer,
    ConversationSerializer,
    ParseRequestSerializer,
    PrecheckSerializer,
    RefineBboxRequestSerializer,
)
from apps.agent.service import _system_prompt, run_parse

logger = logging.getLogger(__name__)


class PrecheckViewSet(viewsets.ViewSet):
    """阶段零：数据质量预检 + 智能大气校正选型。POST /api/v1/llm/precheck

    同步两段式：第一段不带 decisions 返回 need_decision 待确认列表；
    第二段带 decisions 提交用户答复（同意→应用降级 / 拒绝→aborted 中断）。
    """

    serializer_class = PrecheckSerializer
    parser_classes = [MultiPartParser, FormParser]

    def create(self, request):
        serializer = self.serializer_class(
            data=request.data, context={"request": request},
        )
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        upload = data["input_files"][0]
        tmp_dir = Path(settings.MEDIA_ROOT) / "precheck" / uuid.uuid4().hex
        tmp_dir.mkdir(parents=True, exist_ok=True)
        dest = tmp_dir / upload.name
        try:
            with open(dest, "wb") as buf:
                for chunk in upload.chunks(chunk_size=8 * 1024 * 1024):
                    buf.write(chunk)
            result = run_precheck(
                str(dest),
                location=data.get("location"),
                bbox=BaseViewSet._coerce_bbox(data.get("bbox")),
                include_thumbnail=data.get("include_thumbnail", True),
                with_recommend=data.get("with_recommend", False),
                decisions=data.get("decisions"),
            )
        finally:
            # 同步端点：请求结束即清理临时文件，不留残留
            shutil.rmtree(tmp_dir, ignore_errors=True)

        if result.get("error"):
            return Response(
                {"error": result["error"], "status_code": 400},
                status=status.HTTP_400_BAD_REQUEST,
            )
        return Response(result)


class ParseViewSet(viewsets.ViewSet):
    """阶段一：大模型智能输入解析。POST /api/v1/llm/parse"""

    @action(detail=False, methods=["post"])
    def parse(self, request):
        serializer = ParseRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        # bbox 精修需要 TIF 像素：临时落盘供 VLM Agent 测量，请求结束即清理
        tif_path = None
        tmp_dir = None
        tif_file = data.get("tif_file")
        if tif_file:
            tmp_dir = Path(settings.MEDIA_ROOT) / "bbox_refine" / uuid.uuid4().hex
            tmp_dir.mkdir(parents=True, exist_ok=True)
            dest = tmp_dir / sanitize_filename(tif_file.name)
            with open(dest, "wb") as buf:
                for chunk in tif_file.chunks(chunk_size=8 * 1024 * 1024):
                    buf.write(chunk)
            tif_path = str(dest)
        try:
            result = run_parse(
                message=data["message"],
                history=data.get("history") or [],
                module=data.get("module") or None,
                files=data.get("files") or [],
                conversation_id=data.get("conversation_id") or None,
                tif_path=tif_path,
            )
        except Conversation.DoesNotExist:
            return Response(
                {"error": "会话不存在", "status_code": status.HTTP_404_NOT_FOUND},
                status=status.HTTP_404_NOT_FOUND,
            )
        except LlmUnconfigured as exc:
            return Response(
                {"error": str(exc), "status_code": status.HTTP_400_BAD_REQUEST},
                status=status.HTTP_400_BAD_REQUEST,
            )
        except LlmCancelled:
            # 用户点击「停止」：非错误，返回 200 cancelled 供前端展示「已停止」
            return Response({"cancelled": True, "message": "已停止"})
        except LlmError as exc:
            logger.exception("LLM parse 调用失败")
            return Response(
                {"error": f"大模型服务异常：{exc}", "status_code": status.HTTP_502_BAD_GATEWAY},
                status=status.HTTP_502_BAD_GATEWAY,
            )
        finally:
            if tmp_dir:
                shutil.rmtree(tmp_dir, ignore_errors=True)
        return Response(result)

    @action(detail=False, methods=["post"])
    def cancel(self, request):
        """停止当前对话：写入 Redis 取消令牌，正在执行的 parse 链路在下一检查点中断。

        前端点击「停止」时调用（先 abort fetch，再调本端点让后端线程真正停）；
        幂等：无执行中的请求时只是写入一个会过期（60s）的标记，无副作用。
        """
        serializer = CancelRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        if cancel.mark(serializer.validated_data["conversation_id"]):
            return Response({"cancelled": True})
        return Response(
            {"cancelled": False, "error": "取消信号写入失败（Redis 不可用，仅断开前端连接）"},
            status=status.HTTP_502_BAD_GATEWAY,
        )

    @action(detail=False, methods=["get"])
    def ref_candidates(self, request):
        """参照候选字典：GET /api/v1/llm/ref_candidates?module=leg_ena（module 可选）。

        返回数据库参照库（common_user_vectors/s_features）实际存在的省份/区域候选，
        供前端下拉级联与 LLM 检索复用；数据库不可用时返回空列表（200，前端静默回退输入框）。
        """
        from apps.foundation.geo.ref_vector import REF_MODEL_TYPES, query_ref_candidates

        module = request.query_params.get("module")
        if module and (module not in REF_MODEL_TYPES or not REF_MODEL_TYPES.get(module)):
            return Response(
                {"error": f"未知模块 {module}", "status_code": status.HTTP_400_BAD_REQUEST},
                status=status.HTTP_400_BAD_REQUEST,
            )
        model_type = REF_MODEL_TYPES.get(module) if module else None
        data = query_ref_candidates(model_type=model_type)
        data["source"] = "pg" if (data.get("provinces") or data.get("names")) else "empty"
        return Response(data)

    @action(detail=False, methods=["post"])
    def bbox_refine(self, request):
        """矢量面精修专用端点：上传 TIF + 模块/区域，重跑 VLM 参照矢量面精修。

        前端执行前确认弹窗的"补充指令重新精修"调用此端点；返回 refine_vector 完整结果
        （orig_polygons/refined_polygons/confidence/steps/actions/degraded/reason）。
        """
        serializer = RefineBboxRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        tmp_dir = Path(settings.MEDIA_ROOT) / "bbox_refine" / uuid.uuid4().hex
        tmp_dir.mkdir(parents=True, exist_ok=True)
        dest = tmp_dir / sanitize_filename(data["tif_file"].name)
        try:
            with open(dest, "wb") as buf:
                for chunk in data["tif_file"].chunks(chunk_size=8 * 1024 * 1024):
                    buf.write(chunk)

            ref_gdf = None
            ref_polygons = data.get("ref_polygons")
            if ref_polygons:
                from apps.foundation.geo.ref_vector import refine_vector_to_gdf
                ref_gdf = refine_vector_to_gdf(ref_polygons, str(dest))
            else:
                from apps.foundation.geo.ref_vector import (
                    REF_MODEL_TYPES,
                    normalize_ref_value,
                    query_ref_candidates,
                    query_ref_vector,
                )
                model_type = REF_MODEL_TYPES.get(data["module"])
                if model_type:
                    cands = query_ref_candidates(model_type=model_type)
                    province = normalize_ref_value(
                        data.get("province") or None, cands.get("provinces") or []
                    )
                    area_name = normalize_ref_value(
                        data.get("area_name") or None, cands.get("names") or []
                    )
                    ref_gdf = query_ref_vector(
                        model_type,
                        province,
                        area_name,
                        str(dest),
                    )
                else:
                    ref_gdf = None

            result = bbox_agent.refine_vector(
                module=data["module"],
                tif_path=str(dest),
                ref_gdf_4326=ref_gdf,
                intent_text=data.get("instruction") or "",
            )
        except LlmUnconfigured as exc:
            return Response(
                {"error": str(exc), "status_code": status.HTTP_400_BAD_REQUEST},
                status=status.HTTP_400_BAD_REQUEST,
            )
        except LlmError as exc:
            logger.exception("LLM vector_refine 调用失败")
            return Response(
                {"error": f"大模型服务异常：{exc}", "status_code": status.HTTP_502_BAD_GATEWAY},
                status=status.HTTP_502_BAD_GATEWAY,
            )
        except Exception as exc:  # noqa: BLE001 —— 参照查询等失败返回 400，前端提示
            logger.exception("vector_refine 失败")
            return Response(
                {"error": f"矢量面精修失败：{exc}", "status_code": status.HTTP_400_BAD_REQUEST},
                status=status.HTTP_400_BAD_REQUEST,
            )
        finally:
            # 同步端点：请求结束即清理临时 TIF，不留残留
            shutil.rmtree(tmp_dir, ignore_errors=True)
        return Response(result)


class ConversationViewSet(viewsets.ModelViewSet):
    """长期记忆：会话 CRUD 与手动摘要。GET/POST /api/v1/llm/conversations"""

    queryset = (
        Conversation.objects.annotate(message_count=Count("messages")).order_by("-updated_at")
    )
    http_method_names = ["get", "post", "delete"]
    pagination_class = StandardPagination

    def get_serializer_class(self):
        if self.action == "retrieve":
            return ConversationDetailSerializer
        return ConversationSerializer

    @action(detail=True, methods=["post"])
    def summarize(self, request, pk=None):
        convo = self.get_object()
        try:
            result = run_manual_summary(convo, _system_prompt())
        except LlmError as exc:
            return Response(
                {"error": f"手动摘要失败：{exc}", "status_code": status.HTTP_502_BAD_GATEWAY},
                status=status.HTTP_502_BAD_GATEWAY,
            )
        return Response(result)
