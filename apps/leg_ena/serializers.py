from rest_framework import serializers
from apps.api.v1.common.serializers import BaseProcessSerializer


class LegEnaProcessSerializer(BaseProcessSerializer):
    province = serializers.CharField(
        required=False, allow_blank=True,
        help_text="省份/行政区划名称（必传，用于查询水面侵占参照矢量）",
    )
    area_name = serializers.CharField(
        required=False, allow_blank=True,
        help_text="区域名称",
    )
    min_polygon_area = serializers.IntegerField(
        required=False, default=500,
        help_text="最小图斑面积（平方米）",
    )

    allowed_extensions = [".tif", ".tiff"]
    max_upload_size_mb = 2048
