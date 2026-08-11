from rest_framework.routers import DefaultRouter

from . import views

router = DefaultRouter(trailing_slash=False)
router.register("", views.ParseViewSet, basename="llm")
router.register("conversations", views.ConversationViewSet, basename="conversation")
router.register("precheck", views.PrecheckViewSet, basename="precheck")

urlpatterns = router.urls
