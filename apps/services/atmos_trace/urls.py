from rest_framework.routers import DefaultRouter
from . import views

router = DefaultRouter(trailing_slash=False)
router.register("", views.AtmosTraceViewSet, basename="atmos_trace")

urlpatterns = router.urls
