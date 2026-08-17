from rest_framework import serializers
from apps.api.v1.common.serializers import BaseProcessSerializer


class LegOccupyLandProcessSerializer(BaseProcessSerializer):
    min_polygon = serializers.IntegerField(
        required=False, default=500,
        help_text="最小图斑面积（平方米）",
    )
    province = serializers.CharField(
        required=False, allow_blank=True,
        help_text="省份标识（必传，用于查询耕地红线；或在上传文件中提供红线矢量）",
    )
    area_name = serializers.CharField(
        required=False, allow_blank=True,
        help_text="区域名称（配合 province 精确查询耕地红线）",
    )

    allowed_extensions = [".tif", ".tiff"]
    max_upload_size_mb = 2048
