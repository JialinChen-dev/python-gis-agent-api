import json
import re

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
        help_text="可选：用于 bbox 精细修正的 TIF 原图（multipart 上传；解析出粗 bbox 后由 VLM Agent 精修）",
    )
    conversation_id = serializers.IntegerField(
        required=False, allow_null=True,
        help_text="会话 ID；提供后以服务端会话为上下文（忽略 history）",
    )

    allowed_extensions = [".tif", ".tiff"]
    max_upload_size_mb = 2048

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


class CancelRequestSerializer(serializers.Serializer):
    """停止当前对话：POST /api/v1/llm/cancel（写入 Redis 取消令牌，正在执行的 parse 链路轮询命中即中断）。

    body 可选 `agent`（默认 llm_param，前端无感）：取消令牌 Redis key 带 agent 前缀，
    防跨 agent 误取消（多智能体分离后 param/vector 会话各自独立取消）。
    """

    conversation_id = serializers.IntegerField(
        help_text="会话 ID；正在执行 parse 的会话",
    )
    agent = serializers.ChoiceField(
        choices=AGENT_CHOICES, required=False, default="llm_param",
        help_text="所属智能体（默认 llm_param）",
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

    class Meta(ConversationSerializer.Meta):
        fields = ConversationSerializer.Meta.fields + ["messages"]
