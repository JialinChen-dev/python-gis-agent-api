from rest_framework import serializers
from apps.api.v1.common.serializers import BaseProcessSerializer, MultiFileListField


class ForestLandOpticsProcessSerializer(BaseProcessSerializer):
    input_files = MultiFileListField(
        min_length=2,
        max_length=2,
        help_text="上传的两个时相影像文件（前期/后期各一个TIF）",
    )
    judgefunction = serializers.ChoiceField(
        choices=["twice", "once"],
        default="twice",
        help_text="算法类型: twice=双影像CVA, once=单影像RL",
    )
    province = serializers.CharField(
        required=False, allow_blank=True,
        help_text="省份名称（PostgreSQL查询用，必传）",
    )
    area_name = serializers.CharField(
        required=False, allow_blank=True,
        help_text="区域名称（必传）",
    )
    meter = serializers.IntegerField(
        required=False, default=200,
        help_text="最小面积阈值(㎡)",
    )

    allowed_extensions = [".tif", ".tiff"]
    max_upload_size_mb = 2048

    def validate(self, attrs):
        province = attrs.get("province")
        if not province or str(province).strip() in ("", "None"):
            raise serializers.ValidationError("province字段未传入")
        area_name = attrs.get("area_name")
        if not area_name or str(area_name).strip() in ("", "None"):
            raise serializers.ValidationError("area_name字段未传入")
        return attrs
