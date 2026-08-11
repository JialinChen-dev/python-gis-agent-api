from rest_framework.routers import DefaultRouter
from . import views

router = DefaultRouter(trailing_slash=False)
router.register("", views.SeaEaViewSet, basename="sea_ea")

urlpatterns = router.urls
