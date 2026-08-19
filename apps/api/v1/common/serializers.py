import re
from pathlib import Path

from django.conf import settings
from rest_framework import serializers


class TaskHumanReviewSerializer(serializers.Serializer):
    """人工复核请求：POST /api/v1/{module}/tasks/{id}/review（plan §10.9）。

    decision=approve → REVIEWED（接受结果）；decision=reject → REJECTED；
    reject 附带 corrected_params（修正参数）→ 校验后创建修正值重跑子任务（round+1）。
    """

    decision = serializers.ChoiceField(
        choices=[("approve", "approve"), ("reject", "reject")],
        help_text="approve=通过（REVIEWED）；reject=驳回（REJECTED，可附修正参数重跑）",
    )
    corrected_params = serializers.JSONField(
        required=False, allow_null=True,
        help_text="修正后的算法参数（reject 时可选；过模块 JSON Schema 校验，P6）",
    )
    feedback = serializers.CharField(
        required=False, allow_blank=True, allow_null=True,
        help_text="复核意见（记录进 review_data.human_decision）",
    )

    def validate(self, attrs):
        if attrs.get("decision") == "reject":
            cp = attrs.get("corrected_params")
            if cp is not None and not isinstance(cp, dict):
                raise serializers.ValidationError({"corrected_params": "必须是 JSON 对象"})
        return attrs


def sanitize_filename(name: str) -> str:
    """净化文件名：去除路径、空字节、危险字符，限制长度。"""
    name = Path(name).name
    name = name.replace("\x00", "")
    name = re.sub(r'[^\w\.\-]', "_", name)
    name = name.strip(".")
    max_len = getattr(settings, "MAX_FILENAME_LENGTH", 200)
    stem = Path(name).stem[:max_len]
    ext = Path(name).suffix
    return f"{stem}{ext}"


class MultiFileListField(serializers.ListField):
    """从 request.FILES 读取同名多文件列表（key 为 input_files，不带方括号）。"""

    child = serializers.FileField()

    def get_value(self, dictionary):
        request = self.context.get("request")
        if request is not None:
            files = getattr(request, "FILES", None)
            if files is not None:
                values = files.getlist(self.field_name)
                if values:
                    return values
        return super().get_value(dictionary)


class BaseProcessSerializer(serializers.Serializer):
    input_files = MultiFileListField(
        required=False,
        min_length=0,
        max_length=20,
        help_text="上传的文件列表（最多20个）；与 file_refs 至少提供其一",
    )
    file_refs = serializers.ListField(
        child=serializers.CharField(),
        required=False,
        default=list,
        help_text="预览落盘文件路径列表（POST preview 返回的 ref，供大文件免二次上传复用；仅接受服务端 preview 目录内文件）",
    )
    bbox = serializers.CharField(
        required=False, allow_blank=True,
        help_text="经纬度范围: minlon,minlat,maxlon,maxlat（缺省时按全幅处理）",
    )
    output_name = serializers.CharField(
        required=False, default="result",
        help_text="输出文件名前缀",
    )
    refine_vector = serializers.CharField(
        required=False, allow_blank=True, allow_null=True,
        help_text="VLM 精修后的参照矢量面（GeoJSON FeatureCollection 字符串，任务级覆写 create_shp 产物）",
    )

    allowed_extensions = []
    max_upload_size_mb = 2048

    def validate_file_refs(self, value):
        """校验 preview 落盘路径：必须是服务端 MEDIA_ROOT/preview/ 下的既有文件。

        安全红线：客户端只能引用服务端已落盘的预览文件，禁止任意路径（防任意文件读取）。
        """
        preview_root = (Path(settings.MEDIA_ROOT) / "preview").resolve()
        validated = []
        seen = set()
        for ref in value or []:
            p = Path(str(ref))
            try:
                resolved = p.resolve()
            except OSError:
                raise serializers.ValidationError(f"file_refs 路径无效: {ref}")
            if not resolved.is_relative_to(preview_root):
                raise serializers.ValidationError(f"file_refs 仅允许 preview 目录内文件: {ref}")
            if not resolved.is_file():
                raise serializers.ValidationError(f"file_refs 文件不存在: {ref}")
            if resolved in seen:
                raise serializers.ValidationError(f"file_refs 重复: {ref}")
            seen.add(resolved)
            validated.append(str(resolved))
        return validated

    def validate_input_files(self, files):
        validated = []
        seen = set()
        for f in files:
            f.name = sanitize_filename(f.name)
            ext = Path(f.name).suffix.lower()
            if self.allowed_extensions and ext not in self.allowed_extensions:
                raise serializers.ValidationError(
                    f"不支持的文件类型: {ext}，支持: {self.allowed_extensions}"
                )
            if not ext and self.allowed_extensions:
                raise serializers.ValidationError(f"文件 {f.name} 缺少扩展名")
            if f.size > self.max_upload_size_mb * 1024 * 1024:
                raise serializers.ValidationError(
                    f"文件 {f.name} 超过 {self.max_upload_size_mb}MB 限制"
                )
            if f.size <= 0:
                raise serializers.ValidationError(f"文件 {f.name} 为空")
            if f.name in seen:
                raise serializers.ValidationError(f"重复文件名: {f.name}")
            seen.add(f.name)
            validated.append(f)
        return validated

    def validate_output_name(self, value):
        safe = sanitize_filename(value)
        if safe != value:
            raise serializers.ValidationError("输出文件名包含不安全的字符")
        return safe

    def validate(self, attrs):
        """input_files 与 file_refs 至少提供其一（大文件走 preview 落盘 + file_refs 免二次上传）。"""
        if not attrs.get("input_files") and not attrs.get("file_refs"):
            raise serializers.ValidationError("请上传 input_files 或提供 preview 落盘的 file_refs")
        return attrs

    def validate_bbox(self, value):
        if not value:
            return value
        parts = value.split(",")
        if len(parts) != 4:
            raise serializers.ValidationError("bbox 格式错误，需要 minlon,minlat,maxlon,maxlat")
        try:
            coords = [float(p) for p in parts]
        except ValueError:
            raise serializers.ValidationError("bbox 必须为数值")
        if not (-180 <= coords[0] <= 180 and -180 <= coords[2] <= 180):
            raise serializers.ValidationError("经度范围 -180~180")
        if not (-90 <= coords[1] <= 90 and -90 <= coords[3] <= 90):
            raise serializers.ValidationError("纬度范围 -90~90")
        if coords[0] >= coords[2] or coords[1] >= coords[3]:
            raise serializers.ValidationError("min 必须小于 max")
        return value
