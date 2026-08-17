from pathlib import Path
from rest_framework import serializers
from apps.api.v1.common.serializers import BaseProcessSerializer, sanitize_filename


class BlackWaterProcessSerializer(BaseProcessSerializer):
    water_shp = serializers.FileField(
        required=False,
        help_text="水域矢量文件(.shp / .geojson / .zip)，未提供时默认全幅 NDWI 检测",
    )

    allowed_extensions = [".tif", ".tiff"]
    max_upload_size_mb = 2048

    def validate_water_shp(self, f):
        f.name = sanitize_filename(f.name)
        ext = Path(f.name).suffix.lower()
        if ext not in (".shp", ".geojson", ".json", ".zip"):
            raise serializers.ValidationError(f"不支持的水域文件类型: {ext}")
        return f
