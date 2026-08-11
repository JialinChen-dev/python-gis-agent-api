from rest_framework.routers import DefaultRouter
from . import views

router = DefaultRouter(trailing_slash=False)
router.register("", views.LegTsmViewSet, basename="leg_tsm")

urlpatterns = router.urls
