from apps.api.v1.common.views import BaseViewSet
from .serializers import WaterAutoProcessSerializer


class WaterAutoViewSet(BaseViewSet):
    """任务创建统一走 BaseViewSet.process → foundation 任务工厂（不再覆盖 process）。"""
    serializer_class = WaterAutoProcessSerializer
    module_name = "water_auto"
