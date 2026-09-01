import json
import re
from pathlib import Path

from django.conf import settings
from rest_framework import serializers

from apps.api.v1.common.serializers import BaseProcessSerializer, MultiFileListField

from apps.agent.agents import AGENT_CHOICES
from apps.agent.agents.llm_param.schemas import MODULE_MAP
from apps.agent.models import Conversation, ConversationMessage


class JsonListField(serializers.ListField):
    """兼容 multipart 的列表字段：JSON 字符串（前端 JSON.stringify，含 HTML input 包装）或原生 list 都接受。"""

    def _decode(self, value):
        try:
            return json.loads(value)
        except (json.JSONDecodeError, TypeError):
            raise serializers.ValidationError("必须是 JSON 数组")

    def to_internal_value(self, data):
        if isinstance(data, str):
            data = self._decode(data)
        elif isinstance(data, (list, tuple)) and data and all(isinstance(x, str) for x in data):
            data = self._decode(data[0]) if len(data) == 1 else [self._decode(x) for x in data]
        return super().to_internal_value(data)


# 双时相/多时相对话链路：preview 落盘 TIF 全量路径（JSON 数组），逐项校验仅 preview 目录内既有 TIF。
# 与单值 `tif_ref` 校验逻辑保持一致（仅允许服务端已落盘预览文件，防任意路径读取）。
def _validate_tif_refs(value):
    """解析 JSON 数组 + 逐项校验 preview TIF 路径；返回去重后的绝对路径列表。"""
    if not value:
        return []
    try:
        val = json.loads(value) if isinstance(value, str) else value
        items = list(val) if isinstance(val, (list, tuple)) else []
    except (json.JSONDecodeError, TypeError):
        raise serializers.ValidationError("tif_refs 必须是 JSON 数组")
    if not all(isinstance(x, str) for x in items):
        raise serializers.ValidationError("tif_refs 每项必须是字符串路径")
    preview_root = (Path(settings.MEDIA_ROOT) / "preview").resolve()
    out, seen = [], set()
    for raw in items:
        ref = raw.strip()
        if not ref or ref in seen:
            continue
        try:
            resolved = Path(str(ref)).resolve()
        except OSError:
            raise serializers.ValidationError(f"tif_refs 路径无效: {ref}")
        if not resolved.is_relative_to(preview_root):
            raise serializers.ValidationError("tif_refs 仅允许 preview 目录内文件")
        if not resolved.is_file():
            raise serializers.ValidationError(f"tif_refs 文件不存在: {ref}")
        if not any(resolved.name.lower().endswith(ext) for ext in (".tif", ".tiff")):
            raise serializers.ValidationError(f"tif_refs 仅支持 TIF 文件: {ref}")
        seen.add(ref)
        out.append(str(resolved))
    return out


class PrecheckSerializer(BaseProcessSerializer):
    """阶段零：数据质量预检 + 智能大气校正选型请求。

    复用 BaseProcessSerializer 的 sanitize/扩展名/大小/重复名/bbox 校验；
    覆盖 input_files 上限为恰好 1 个 TIF；decisions 为第二段用户答复。
    """

    input_files = MultiFileListField(
        min_length=1, max_length=1, help_text="待质检 TIF（恰好 1 个）",
    )
    location = serializers.JSONField(
        required=False, allow_null=True,
        help_text='地理提示，如 {"name":"巢湖","water_type":"inland"}',
    )
    include_thumbnail = serializers.BooleanField(
        required=False, default=True, help_text="响应是否附带 512px 缩略图 base64",
    )
    with_recommend = serializers.BooleanField(
        required=False, default=False,
        help_text="即使预检通过也强制检索替代影像（默认仅 reject 时检索）",
    )
    decisions = serializers.JSONField(
        required=False, allow_null=True,
        help_text='第二段用户答复：[{"decision_id":"atmos_not_configured","consent":true}]',
    )
    allowed_extensions = [".tif", ".tiff"]
    max_upload_size_mb = 2048

    def validate_location(self, value):
        if not isinstance(value, dict):
            return None
        # water_type 非法值宽容置空，不因地理提示报错阻塞预检
        if value.get("water_type") not in ("inland", "coastal"):
            value = {k: v for k, v in value.items() if k != "water_type"}
        return value

    # 与 precheck.py 的降级点 decision_id 保持同步（未知 id 直接 400）
    VALID_DECISION_IDS = {"vlm_failed", "atmos_not_configured", "recommend_unavailable"}

    def validate_decisions(self, value):
        if value is None:
            return None
        if not isinstance(value, list):
            raise serializers.ValidationError("decisions 必须是数组")
        for d in value:
            if not isinstance(d, dict) or not d.get("decision_id") or not isinstance(d.get("consent"), bool):
                raise serializers.ValidationError(
                    'decisions 每项需为 {"decision_id": "<决策ID>", "consent": true|false}'
                )
            if d["decision_id"] not in self.VALID_DECISION_IDS:
                raise serializers.ValidationError(f"未知 decision_id: {d['decision_id']}")
        return value


class ParseRequestSerializer(serializers.Serializer):
    module = serializers.CharField(
        required=False, allow_blank=True,
        help_text="算法模块 key；为空则让大模型自动 select_module",
    )
    message = serializers.CharField(
        help_text="用户自然语言需求",
    )
    history = JsonListField(
        child=serializers.DictField(),
        required=False, default=list,
        help_text="会话历史 [{role, content}]",
    )
    files = JsonListField(
        child=serializers.DictField(),
        required=False, default=list,
        help_text="已上传文件元数据 [{name, size}]",
    )
    tif_file = serializers.FileField(
        required=False, allow_null=True,
        help_text="可选：主影像 TIF 原图（multipart 上传，首张=前期/基线；bbox 精细修正 + vlm/planner 用）",
    )
    tif_ref = serializers.CharField(
        required=False, allow_blank=True, allow_null=True,
        help_text="可选：主影像 preview 落盘 TIF 路径（POST preview 返回的 ref；刷新恢复的上传条目无 raw File 时经此复用）",
    )
    tif_files = MultiFileListField(
        required=False, min_length=0, max_length=20,
        help_text='可选：全量 TIF 原图（多同名 tif_files，含主影像；双时相/多时相模块传多张）',
    )
    tif_refs = serializers.CharField(
        required=False, allow_blank=True, allow_null=True,
        help_text='可选：全量 preview 落盘 TIF 路径的 JSON 数组（含主影像 ref；无 raw File 的恢复条目经此免二次上传）',
    )
    conversation_id = serializers.IntegerField(
        required=False, allow_null=True,
        help_text="会话 ID；提供后以服务端会话为上下文（忽略 history）",
    )
    approved_plan = serializers.JSONField(
        required=False, allow_null=True,
        help_text='用户确认的委派计划（含 steps 列表），提供后跳过计划段直接执行',
    )
    approved_workflow = serializers.JSONField(
        required=False, allow_null=True,
        help_text=(
            '可选（R1 计划先行确认）：用户确认的固定流水线 {"workflow_id", "inputs"}，'
            '提供后启动工作流并返回 run_id；workflow_id 为空表确认「按通用编排执行」→ 走通用 parse',
        ),
    )

    allowed_extensions = [".tif", ".tiff"]
    max_upload_size_mb = 2048

    def validate_tif_files(self, files):
        if not files:
            return []
        for f in files:
            name = (getattr(f, "name", "") or "").lower()
            if not any(name.endswith(ext) for ext in self.allowed_extensions):
                raise serializers.ValidationError("仅支持 TIF 文件")
            if f.size > self.max_upload_size_mb * 1024 * 1024:
                raise serializers.ValidationError(
                    f"TIF 文件超过 {self.max_upload_size_mb}MB 限制"
                )
            if f.size <= 0:
                raise serializers.ValidationError("TIF 文件为空")
        return list(files)

    def validate_tif_refs(self, value):
        return _validate_tif_refs(value)

    def validate_tif_file(self, value):
        if value is None:
            return None
        name = (getattr(value, "name", "") or "").lower()
        if not any(name.endswith(ext) for ext in self.allowed_extensions):
            raise serializers.ValidationError("bbox 修正仅支持 TIF 文件")
        if value.size > self.max_upload_size_mb * 1024 * 1024:
            raise serializers.ValidationError(
                f"TIF 文件超过 {self.max_upload_size_mb}MB 限制"
            )
        if value.size <= 0:
            raise serializers.ValidationError("TIF 文件为空")
        return value

    def validate_tif_ref(self, value):
        """校验 preview 落盘 TIF 路径（复用 common.file_refs 的安全校验：仅 preview 目录内既有文件）。"""
        if not value:
            return None
        preview_root = (Path(settings.MEDIA_ROOT) / "preview").resolve()
        try:
            resolved = Path(str(value)).resolve()
        except OSError:
            raise serializers.ValidationError("tif_ref 路径无效")
        if not resolved.is_relative_to(preview_root):
            raise serializers.ValidationError("tif_ref 仅允许 preview 目录内文件")
        if not resolved.is_file():
            raise serializers.ValidationError("tif_ref 文件不存在")
        if not any(resolved.name.lower().endswith(ext) for ext in self.allowed_extensions):
            raise serializers.ValidationError("tif_ref 仅支持 TIF 文件")
        return str(resolved)

    def validate(self, attrs):
        if not attrs.get("tif_file") and not attrs.get("tif_ref"):
            return attrs
        if attrs.get("tif_file") and attrs.get("tif_ref"):
            raise serializers.ValidationError("tif_file 与 tif_ref 二选一，不能同时提供")
        return attrs


class CancelRequestSerializer(serializers.Serializer):
    """停止当前对话：POST /api/v1/llm/cancel（写入 Redis 取消令牌，正在执行的 parse 链路轮询命中即中断）。

    body 可选 `agent`（默认 llm_param，前端无感）：取消令牌 Redis key 带 agent 前缀，
    防跨 agent 误取消（多智能体分离后 param/vector 会话各自独立取消）。

    body 可选 `scope`（默认 round，plan §8.5）：
    - "round"：停本轮（现有行为）；
    - "loop"：停执行循环（已完成子 agent 结果保留，未执行的不再委派）。
    """

    conversation_id = serializers.IntegerField(
        help_text="会话 ID；正在执行 parse 的会话",
    )
    agent = serializers.ChoiceField(
        choices=AGENT_CHOICES, required=False, default="llm_param",
        help_text="所属智能体（默认 llm_param）",
    )
    scope = serializers.ChoiceField(
        choices=[("round", "round"), ("loop", "loop")],
        required=False, default="round",
        help_text="取消范围：round=停本轮（默认），loop=停执行循环",
    )


class RefineBboxRequestSerializer(serializers.Serializer):
    """矢量面精修专用端点：上传 TIF + 模块/区域，重跑 VLM 参照矢量面精修（可带补充指令）。

    前端确认弹窗"补充指令重新精修"调用此端点；bbox 仅作轻量参考（非 VLM 像素精修目标）。
    """

    tif_file = serializers.FileField(
        help_text="TIF 原图（multipart 上传，供 VLM 看影像判断漏加/多余）",
    )
    module = serializers.CharField(
        help_text="算法模块 key（须在 MODULE_MAP 中）",
    )
    province = serializers.CharField(
        required=False, allow_blank=True, allow_null=True,
        help_text="省份/区域（用于查询参照矢量面）",
    )
    area_name = serializers.CharField(
        required=False, allow_blank=True, allow_null=True,
        help_text="区域名称",
    )
    bbox = serializers.CharField(
        required=False, allow_blank=True, allow_null=True,
        help_text="bbox：minlon,minlat,maxlon,maxlat（EPSG:4326，逗号分隔），仅作范围参考",
    )
    ref_polygons = serializers.CharField(
        required=False, allow_blank=True, allow_null=True,
        help_text="原始参照面 GeoJSON FeatureCollection 字符串（可选，不传则查 PG 或从会话恢复）",
    )
    conversation_id = serializers.IntegerField(
        required=False, allow_null=True,
        help_text="会话 ID（agent=vlm_vector）；带会话时从会话恢复上轮精修面作为本轮参照面",
    )
    instruction = serializers.CharField(
        required=False, allow_blank=True, allow_null=True,
        help_text='补充指令，如"西北角那片水体漏标了，加上"；留空则按模块目标特征精修',
    )

    allowed_extensions = [".tif", ".tiff"]
    max_upload_size_mb = 2048

    BBOX_RE = re.compile(
        r"^\s*-?\d+(\.\d+)?\s*,\s*-?\d+(\.\d+)?\s*,\s*-?\d+(\.\d+)?\s*,\s*-?\d+(\.\d+)?\s*$"
    )

    def validate_module(self, value):
        if value not in MODULE_MAP:
            raise serializers.ValidationError(f"未知模块: {value}")
        return value

    def validate_bbox(self, value):
        if not value:
            return None
        if not self.BBOX_RE.match(value):
            raise serializers.ValidationError(
                "bbox 需为 minlon,minlat,maxlon,maxlat（EPSG:4326，逗号分隔）"
            )
        return value

    def validate_tif_file(self, value):
        if value is None:
            return None
        name = (getattr(value, "name", "") or "").lower()
        if not any(name.endswith(ext) for ext in self.allowed_extensions):
            raise serializers.ValidationError("矢量面精修仅支持 TIF 文件")
        if value.size > self.max_upload_size_mb * 1024 * 1024:
            raise serializers.ValidationError(
                f"TIF 文件超过 {self.max_upload_size_mb}MB 限制"
            )
        if value.size <= 0:
            raise serializers.ValidationError("TIF 文件为空")
        return value


class StreamRequestSerializer(serializers.Serializer):
    """执行循环 SSE 长连接：POST /api/v1/llm/stream。

    plan 为已确认的委派计划（含 steps 列表）；tif_file 可选上传（vlm_vector
    步骤需要 TIF 像素时）；message 为用户原始需求（作为 vlm_vector intent_text）。

    **WorkflowTool 模式（docs/WorkflowTool工作流工具方案.md §5）**：提供可选
    `workflow_run_id` 时走 workflow 模式（忽略 plan）——执行代码层编排的流水线
    （journal 持久化 + 步骤哈希缓存），事件流新增 workflow_started。
    """

    conversation_id = serializers.IntegerField(
        help_text="会话 ID（agent=lead；workflow 模式复用同一会话）",
    )
    plan = serializers.JSONField(
        required=False, allow_null=True,
        help_text='已确认的委派计划：{"plan": str, "steps": [{"agent", "task", "inputs"}]}（workflow 模式忽略）',
    )
    workflow_run_id = serializers.CharField(
        required=False, allow_blank=True, allow_null=True,
        help_text="可选：WorkflowTool 工作流运行 ID（start_workflow 返回；提供时走 workflow 模式，忽略 plan）",
    )
    message = serializers.CharField(
        required=False, allow_blank=True, default="",
        help_text="用户原始需求（vlm_vector intent_text 用）",
    )
    tif_file = serializers.FileField(
        required=False, allow_null=True,
        help_text="可选：主影像 TIF 原图（multipart 上传，首张=前期/基线；vlm_vector 步骤测量像素用）",
    )
    tif_ref = serializers.CharField(
        required=False, allow_blank=True, allow_null=True,
        help_text="可选：主影像 preview 落盘 TIF 路径（刷新恢复的上传条目无 raw File 时经此复用）",
    )
    tif_files = MultiFileListField(
        required=False, min_length=0, max_length=20,
        help_text='可选：全量 TIF 原图（多同名 tif_files，含主影像；双时相/多时相模块传多张）',
    )
    tif_refs = serializers.CharField(
        required=False, allow_blank=True, allow_null=True,
        help_text='可选：全量 preview 落盘 TIF 路径的 JSON 数组（含主影像 ref）',
    )

    allowed_extensions = [".tif", ".tiff"]
    max_upload_size_mb = 2048

    def validate_plan(self, value):
        if value is None:
            return None
        if not isinstance(value, dict) or not isinstance(value.get("steps"), list):
            raise serializers.ValidationError('plan 需为 {"steps": [{"agent","task","inputs"}]}')
        return value

    def validate_workflow_run_id(self, value):
        # run_id 必须是 uuid4 hex（与 journal._run_dir 的防路径遍历校验一致）
        if value and not (
            len(value) == 32 and all(c in "0123456789abcdef" for c in value)
        ):
            raise serializers.ValidationError("workflow_run_id 非法")
        return value or None

    def validate_tif_files(self, files):
        if not files:
            return []
        for f in files:
            name = (getattr(f, "name", "") or "").lower()
            if not any(name.endswith(ext) for ext in self.allowed_extensions):
                raise serializers.ValidationError("仅支持 TIF 文件")
            if f.size > self.max_upload_size_mb * 1024 * 1024:
                raise serializers.ValidationError(
                    f"TIF 文件超过 {self.max_upload_size_mb}MB 限制"
                )
            if f.size <= 0:
                raise serializers.ValidationError("TIF 文件为空")
        return list(files)

    def validate_tif_refs(self, value):
        return _validate_tif_refs(value)

    def validate_tif_file(self, value):
        if value is None:
            return None
        name = (getattr(value, "name", "") or "").lower()
        if not any(name.endswith(ext) for ext in self.allowed_extensions):
            raise serializers.ValidationError("仅支持 TIF 文件")
        if value.size > self.max_upload_size_mb * 1024 * 1024:
            raise serializers.ValidationError(
                f"TIF 文件超过 {self.max_upload_size_mb}MB 限制"
            )
        if value.size <= 0:
            raise serializers.ValidationError("TIF 文件为空")
        return value

    def validate_tif_ref(self, value):
        """校验 preview 落盘 TIF 路径（与 parse 一致：仅 preview 目录内既有 TIF）。"""
        if not value:
            return None
        preview_root = (Path(settings.MEDIA_ROOT) / "preview").resolve()
        try:
            resolved = Path(str(value)).resolve()
        except OSError:
            raise serializers.ValidationError("tif_ref 路径无效")
        if not resolved.is_relative_to(preview_root):
            raise serializers.ValidationError("tif_ref 仅允许 preview 目录内文件")
        if not resolved.is_file():
            raise serializers.ValidationError("tif_ref 文件不存在")
        if not any(resolved.name.lower().endswith(ext) for ext in self.allowed_extensions):
            raise serializers.ValidationError("tif_ref 仅支持 TIF 文件")
        return str(resolved)

    def validate(self, attrs):
        if not attrs.get("tif_file") and not attrs.get("tif_ref"):
            return attrs
        if attrs.get("tif_file") and attrs.get("tif_ref"):
            raise serializers.ValidationError("tif_file 与 tif_ref 二选一，不能同时提供")
        return attrs


class ConfirmRequestSerializer(serializers.Serializer):
    """确认点上行：POST /api/v1/llm/confirm。

    body：confirm_id + approved + 可选 feedback（修改建议）。
    approved=true 恢复子 agent；feedback 有值追加为 user 消息注入子 agent 上下文。
    """

    confirm_id = serializers.CharField(
        help_text="SSE agent_confirm_request 事件返回的确认点 ID",
    )
    approved = serializers.BooleanField(
        default=True, help_text="是否确认",
    )
    feedback = serializers.CharField(
        required=False, allow_blank=True, allow_null=True,
        help_text="修改建议（approved=false 时必填说明原因，可空）",
    )


class ReviewTriggerSerializer(serializers.Serializer):
    """手动重审：POST /api/v1/llm/review（plan §10.9）。

    body {task_id}：同步跑一次审核并落 review_data/状态（不自动重跑，
    auto_rerun=False，由人工复核端点接管后续决策）。
    """

    task_id = serializers.IntegerField(help_text="待重审任务 ID")


class ReportTriggerSerializer(serializers.Serializer):
    """手动生成/重新生成报告：POST /api/v1/llm/report（plan §13.5 手动触发）。

    body {task_id}：同步跑一次报告生成并覆盖写 result_data['report']（幂等重生成）。
    """

    task_id = serializers.IntegerField(help_text="待生成报告的任务 ID")


class ConversationMessageSerializer(serializers.ModelSerializer):
    class Meta:
        model = ConversationMessage
        fields = ["id", "role", "content", "data", "token_count", "created_at"]


class ConversationSerializer(serializers.ModelSerializer):
    summary = serializers.CharField(source="summary_text", read_only=True)
    message_count = serializers.IntegerField(read_only=True)

    class Meta:
        model = Conversation
        fields = [
            "id", "agent", "title", "status", "context_percent", "summary",
            "message_count", "created_at", "updated_at",
        ]
        read_only_fields = [
            "id", "agent", "status", "context_percent", "summary",
            "message_count", "created_at", "updated_at",
        ]


class ConversationDetailSerializer(ConversationSerializer):
    messages = ConversationMessageSerializer(many=True, read_only=True)
    exec_done = serializers.SerializerMethodField()
    exec_total = serializers.SerializerMethodField()
    pending_confirm = serializers.SerializerMethodField()

    class Meta(ConversationSerializer.Meta):
        fields = ConversationSerializer.Meta.fields + [
            "messages", "exec_done", "exec_total", "pending_confirm",
        ]

    # ---- 阶段四跨会话执行游标（§8.8）：供前端断连后重弹确认框与进度展示 ----
    def _exec(self, obj):
        from apps.agent.util import execstate

        state = execstate.get_exec(obj.id, obj.agent)
        if state is None:  # 无游标/降级 → 全部归零，绝不抛
            return None, None, None
        return (
            len(state.get("done_indices") or []),
            len(state.get("steps") or []),
            state.get("pending_confirm"),
        )

    def get_exec_done(self, obj):
        done, _total, _pc = self._exec(obj)
        return done or 0

    def get_exec_total(self, obj):
        _done, total, _pc = self._exec(obj)
        return total or 0

    def get_pending_confirm(self, obj):
        _done, _total, pc = self._exec(obj)
        return pc
