from rest_framework.routers import DefaultRouter
from . import views

router = DefaultRouter(trailing_slash=False)
router.register("", views.BlackWaterViewSet, basename="black_water")

urlpatterns = router.urls
