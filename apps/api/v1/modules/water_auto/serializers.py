from rest_framework import serializers
from apps.api.v1.common.serializers import BaseProcessSerializer

ALGO_CHOICES = [
    ("CHI", "叶绿素浓度反演"),
    ("TSS", "悬浮固体浓度"),
    ("SD", "水体透明度"),
    ("WBI", "水华识别"),
    ("ZD", "浊度"),
    ("HUANG", "黄藻识别"),
]


class WaterAutoProcessSerializer(BaseProcessSerializer):
    algo = serializers.ChoiceField(
        choices=ALGO_CHOICES,
        help_text="算法类型（CHI/TSS/SD/ZD 依赖 spatial 库水体掩膜参照；WBI 依赖水华真实值参照）",
    )
    province = serializers.CharField(
        required=False, allow_blank=True,
        help_text="省份/行政区划名称（可选，用于查询水体掩膜/水华真实值参照矢量，需与导入数据逐字符一致）",
    )
    name = serializers.CharField(
        required=False, allow_blank=True,
        help_text="区域名称（可选）",
    )
    red_band = serializers.IntegerField(
        required=False, default=4,
        help_text="红波段编号（标准 Sentinel-2 为 B4；其他波段顺序影像请按实际传值）",
    )
    nir_band = serializers.IntegerField(
        required=False, default=8,
        help_text="近红外波段编号（标准 Sentinel-2 为 B8；其他波段顺序影像请按实际传值）",
    )
    min_polygon = serializers.IntegerField(
        required=False, default=500,
        help_text="最小图斑面积（平方米）",
    )
    generate_png = serializers.BooleanField(
        required=False, default=True,
        help_text="是否生成 PNG 预览图",
    )
    generate_vector = serializers.BooleanField(
        required=False, default=False,
        help_text="是否生成矢量文件",
    )
    huang_water_tif = serializers.CharField(
        required=False, allow_blank=True,
        help_text="黄藻检测用水体掩膜 TIF 路径",
    )
    huang_vegetation_tif = serializers.CharField(
        required=False, allow_blank=True,
        help_text="黄藻检测用植被掩膜 TIF 路径",
    )

    allowed_extensions = [".tif", ".tiff"]
    max_upload_size_mb = 2048
