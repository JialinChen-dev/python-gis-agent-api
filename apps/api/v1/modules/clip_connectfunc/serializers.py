from apps.api.v1.common.serializers import BaseProcessSerializer
from rest_framework import serializers


class ClipConnectfuncProcessSerializer(BaseProcessSerializer):
    province = serializers.CharField(help_text="省份名称（必传，用于查询河流参照矢量）")
    name = serializers.CharField(
        required=False, allow_blank=True,
        help_text="区域名称（必传，配合 province 精确查询参照矢量）",
    )
    callback_url = serializers.URLField(
        required=False,
        help_text="任务完成后的回调 URL（仅允许公网 http/https 地址，拒绝内网/环回/元数据目标）",
    )

    def validate_callback_url(self, value):
        from apps.foundation.netguard import validate_public_url

        if not value:
            return value
        try:
            return validate_public_url(value)
        except ValueError as exc:
            raise serializers.ValidationError(f"callback_url 不允许：{exc}")

    allowed_extensions = [".tif", ".tiff"]
    max_upload_size_mb = 2048
