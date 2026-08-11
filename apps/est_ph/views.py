from apps.core.views import BaseViewSet
from .serializers import EstPhProcessSerializer


class EstPhViewSet(BaseViewSet):
    serializer_class = EstPhProcessSerializer
    module_name = "est_ph"
