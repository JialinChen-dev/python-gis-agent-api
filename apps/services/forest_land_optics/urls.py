from rest_framework.routers import DefaultRouter
from . import views

router = DefaultRouter(trailing_slash=False)
router.register("", views.ForestLandOpticsViewSet, basename="forest_land_optics")

urlpatterns = router.urls
