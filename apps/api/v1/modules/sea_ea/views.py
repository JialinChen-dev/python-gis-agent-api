from apps.api.v1.common.views import BaseViewSet
from .serializers import SeaEaProcessSerializer


class SeaEaViewSet(BaseViewSet):
    """任务创建统一走 BaseViewSet.process → foundation 任务工厂（不再覆盖 process）。"""
    serializer_class = SeaEaProcessSerializer
    module_name = "sea_ea"
