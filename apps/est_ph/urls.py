from rest_framework.routers import DefaultRouter
from . import views

router = DefaultRouter(trailing_slash=False)
router.register("", views.EstPhViewSet, basename="est_ph")

urlpatterns = router.urls
