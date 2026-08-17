from rest_framework import serializers
from apps.api.v1.common.serializers import BaseProcessSerializer


class VgtDesProcessSerializer(BaseProcessSerializer):
    province = serializers.CharField(
        required=False, allow_blank=True,
        help_text="省份标识（用于查询草地掩膜参照矢量）",
    )
    grass_path = serializers.CharField(
        required=False, allow_blank=True,
        help_text="草地掩膜路径",
    )
    areaname = serializers.CharField(
        required=False, allow_blank=True,
        help_text="区域名称（配合 province 精确查询参照矢量）",
    )
    algo = serializers.ChoiceField(
        choices=[("runtask", "双时相变化检测"), ("indextask", "单时相指标")],
        default="runtask",
        help_text="算法类型",
    )

    allowed_extensions = [".tif", ".tiff"]
    max_upload_size_mb = 2048

    def validate(self, attrs):
        attrs = super().validate(attrs)
        algo = attrs.get("algo", "runtask")
        files = attrs.get("input_files") or []
        expected = 2 if algo == "runtask" else 1
        if len(files) != expected:
            raise serializers.ValidationError(
                {"input_files": f"{algo} 模式需要恰好 {expected} 张 TIF 输入，当前收到 {len(files)} 张"}
            )
        return attrs
