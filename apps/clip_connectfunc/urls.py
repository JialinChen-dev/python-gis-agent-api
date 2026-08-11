from rest_framework.routers import DefaultRouter
from . import views

router = DefaultRouter(trailing_slash=False)
router.register("", views.ClipConnectfuncViewSet, basename="clip_connectfunc")

urlpatterns = router.urls
