from rest_framework.routers import DefaultRouter

from . import views
from .stream_views import ConfirmViewSet, StreamViewSet

router = DefaultRouter(trailing_slash=False)
router.register("", views.ParseViewSet, basename="llm")
router.register("conversations", views.ConversationViewSet, basename="conversation")
router.register("precheck", views.PrecheckViewSet, basename="precheck")
router.register("stream", StreamViewSet, basename="stream")
router.register("confirm", ConfirmViewSet, basename="confirm")

urlpatterns = router.urls
