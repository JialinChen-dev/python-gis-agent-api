from rest_framework import serializers

from apps.api.v1.common.serializers import BaseProcessSerializer


class AtmosTraceProcessSerializer(BaseProcessSerializer):
    allowed_extensions = [".tif", ".tiff"]
    max_upload_size_mb = 2048

    concavity = serializers.FloatField(
        required=False,
        allow_null=True,
        min_value=0,
        max_value=20,
        help_text="轮廓贴合度（像素边长阈值，越小越贴合实际污染形状，越大越接近凸包；缺省=凸包）",
    )
