from rest_framework import serializers
from apps.api.v1.common.serializers import BaseProcessSerializer


class LegTsmProcessSerializer(BaseProcessSerializer):
    province = serializers.CharField(
        required=False, allow_blank=True,
        help_text="省份名（可选；提供则查询非法排污参照掩膜，未提供则使用 NDWI 自动水体提取）",
    )

    allowed_extensions = [".tif", ".tiff"]
    max_upload_size_mb = 2048
