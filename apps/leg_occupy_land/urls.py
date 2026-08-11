from rest_framework.routers import DefaultRouter
from . import views

router = DefaultRouter(trailing_slash=False)
router.register("", views.LegOccupyLandViewSet, basename="leg_occupy_land")

urlpatterns = router.urls
