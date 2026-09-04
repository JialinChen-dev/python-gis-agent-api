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

from apps.agent.agents import get_agent
from apps.agent.agents.llm_param.agent import run_parse
from apps.agent.agents.llm_param.prompts import _system_prompt
from apps.agent.agents.vlm_vector.agent import persist_vector_result, vector_conversation
from apps.agent.models import Conversation
from apps.agent.util import cancel
from apps.agent.util.context import run_manual_summary
from apps.agent.util.llm_client import LlmCancelled, LlmError, LlmUnconfigured
from apps.agent.util.precheck import run_precheck

from .serializers import (
    CancelRequestSerializer,
    ConversationDetailSerializer,
    ConversationSerializer,
    ParseRequestSerializer,
    PrecheckSerializer,
    RefineBboxRequestSerializer,
    ReportTriggerSerializer,
    ReviewTriggerSerializer,
)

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
        # bbox 精修需要 TIF 像素：临时落盘供 VLM Agent 测量，请求结束即清理。
        # tif_ref（preview 落盘 TIF，刷新恢复条目免二次上传）直接复用，不落盘。
        # 主影像（首张=前期/基线）供 vlm/planner 与计划决策；全量时相仅执行阶段（/stream）真正消费，
        # 此处仍从 tif_files/tif_refs 兜底取主影像，保证双时相恢复条目（仅 tif_refs）也有主影像可用。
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
        elif data.get("tif_ref"):
            tif_path = data["tif_ref"]
        elif data.get("tif_refs"):
            tif_refs = data["tif_refs"]
            tif_path = tif_refs[0] if tif_refs else None
        try:
            result = run_parse(
                message=data["message"],
                history=data.get("history") or [],
                module=data.get("module") or None,
                files=data.get("files") or [],
                conversation_id=data.get("conversation_id") or None,
                tif_path=tif_path,
                approved_plan=data.get("approved_plan"),
                approved_workflow=data.get("approved_workflow"),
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
        body 可选 `agent`（默认 llm_param；Redis key 带 agent 前缀，防跨 agent 误取消）。
        """
        serializer = CancelRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        agent = serializer.validated_data.get("agent") or "llm_param"
        scope = serializer.validated_data.get("scope") or "round"
        if cancel.mark(serializer.validated_data["conversation_id"], agent=agent, scope=scope):
            return Response({"cancelled": True, "scope": scope})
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
        会话（plan §6）：无 conversation_id 自动创建 agent="vlm_vector" 会话并落库；
        带 conversation_id 从会话恢复上轮 refined_polygons 作为本轮参照面；响应返回
        conversation_id（带会话时为原会话，否则为新创建的 vector 会话）。
        """
        serializer = RefineBboxRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        convo, restored_polygons = vector_conversation(data.get("conversation_id"))
        if convo is None:
            return Response(
                {"error": "会话不存在", "status_code": status.HTTP_404_NOT_FOUND},
                status=status.HTTP_404_NOT_FOUND,
            )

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
            elif restored_polygons:
                # 会话恢复：以上轮精修面（GeoJSON）作为本轮参照面，增量精修
                from apps.foundation.geo.ref_vector import refine_vector_to_gdf
                ref_gdf = refine_vector_to_gdf(restored_polygons, str(dest))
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

            vector_agent = get_agent("vlm_vector")
            if vector_agent is None:
                return Response(
                    {"error": "vlm_vector agent 未注册", "status_code": status.HTTP_500_INTERNAL_SERVER_ERROR},
                    status=status.HTTP_500_INTERNAL_SERVER_ERROR,
                )
            result = vector_agent.run(
                module=data["module"],
                tif_path=str(dest),
                ref_gdf_4326=ref_gdf,
                intent_text=data.get("instruction") or "",
            )
            persist_vector_result(convo, result)
            result["conversation_id"] = convo.id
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

    @action(detail=False, methods=["post"])
    def review(self, request):
        """手动重审（plan §10.9）：POST /api/v1/llm/review，body {task_id}。

        同步跑一次审核并落 review_data/状态迁移（auto_rerun=False，不自动重跑——
        失败置 PENDING_REVIEW，由人工复核端点/弹窗接管后续决策）。供测试与「重新审核」。
        """
        from apps.foundation.models import TaskResult
        from apps.agent.tasks.review import run_task_review_impl

        serializer = ReviewTriggerSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        task_id = serializer.validated_data["task_id"]
        task, _review = run_task_review_impl(task_id, auto_rerun=False)
        if task is None:
            return Response(
                {"error": "任务不存在", "status_code": status.HTTP_404_NOT_FOUND},
                status=status.HTTP_404_NOT_FOUND,
            )
        return Response(task.to_dict(request=request))

    @action(detail=False, methods=["post"])
    def report(self, request):
        """手动生成/重新生成报告（plan §13.5 手动触发）：POST /api/v1/llm/report，body {task_id}。

        同步跑一次报告生成并覆盖写 result_data['report']（幂等重生成），供「重新生成」与
        测试使用。任务不存在 → 404。
        """
        from apps.agent.tasks.report import run_task_report_impl
        from apps.foundation.models import TaskResult

        serializer = ReportTriggerSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        task_id = serializer.validated_data["task_id"]
        task, report = run_task_report_impl(task_id)
        if task is None:
            return Response(
                {"error": "任务不存在", "status_code": status.HTTP_404_NOT_FOUND},
                status=status.HTTP_404_NOT_FOUND,
            )
        data = task.to_dict(request=request)
        # to_dict 对 pending_review/非终态任务不返回 result_data（状态门控），但报告已生成、
        # 前端需立即拿到回显（手动/重生成端点）。故显式把本次生成的报告写回响应 result_data，
        # 保证前端 `task?.result_data?.report` 一定有值（与 store.report 权威落点一致）。
        if report and isinstance(report, dict):
            rd = dict(data.get("result_data") or {})
            rd["report"] = report
            data["result_data"] = rd
        elif data.get("status") in (TaskResult.Status.SUCCESS, TaskResult.Status.REVIEWED):
            # 无 report 的终态可交付任务：从库读既有 report 兜底（重生成失败仅保留已有数据时）
            rd = dict(data.get("result_data") or {})
            if rd.get("report") is None:
                existing = (task.result_data or {}).get("report")
                if existing:
                    rd["report"] = existing
                    data["result_data"] = rd
        return Response(data)


class ConversationViewSet(viewsets.ModelViewSet):
    """长期记忆：会话 CRUD 与手动摘要。GET/POST /api/v1/llm/conversations

    `?agent=` 查询过滤（缺省 llm_param 兼容现状）：param 会话只查 agent="llm_param"；
    vector 会话由 bbox_refine 内部创建/复用，不暴露独立列表端点，但可显式 ?agent=vlm_vector 查看。
    """

    http_method_names = ["get", "post", "delete"]
    pagination_class = StandardPagination

    def get_queryset(self):
        if self.action != "list":
            # 详情/删除不过滤 agent：Lead 编排会话（agent=lead）也要能按 pk 直取，否则 404
            return Conversation.objects.all().annotate(message_count=Count("messages"))

        agent = self.request.query_params.get("agent") or "llm_param"
        return (
            Conversation.objects.filter(agent=agent)
            .annotate(message_count=Count("messages"))
            .order_by("-updated_at")
        )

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
