from apps.api.v1.common.views import BaseViewSet
from .serializers import LegEnaProcessSerializer


class LegEnaViewSet(BaseViewSet):
    """任务创建统一走 BaseViewSet.process → foundation 任务工厂（不再覆盖 process）。"""
    serializer_class = LegEnaProcessSerializer
    module_name = "leg_ena"
