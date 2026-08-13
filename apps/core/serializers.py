import re
from pathlib import Path

from django.conf import settings
from rest_framework import serializers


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
        min_length=1,
        max_length=20,
        help_text="上传的文件列表（最多20个）",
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
