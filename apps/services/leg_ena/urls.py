from rest_framework.routers import DefaultRouter
from . import views

router = DefaultRouter(trailing_slash=False)
router.register("", views.LegEnaViewSet, basename="leg_ena")

urlpatterns = router.urls
