from apps.api.v1.common.views import BaseViewSet
from .serializers import BlackWaterProcessSerializer


class BlackWaterViewSet(BaseViewSet):
    """black_water：water_shp 附属文件经任务工厂 attachments 通道统一落盘入队。"""

    serializer_class = BlackWaterProcessSerializer
    module_name = "black_water"

    def _process_params_and_attachments(self, validated_data):
        params = {
            k: v for k, v in validated_data.items()
            if k not in ("input_files", "file_refs", "water_shp")
        }
        water_shp = validated_data.get("water_shp")
        attachments = {"water_shp": water_shp} if water_shp else {}
        return params, attachments
