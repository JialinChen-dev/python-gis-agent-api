from apps.core.views import BaseViewSet
from .serializers import AtmosTraceProcessSerializer


class AtmosTraceViewSet(BaseViewSet):
    serializer_class = AtmosTraceProcessSerializer
    module_name = "atmos_trace"
