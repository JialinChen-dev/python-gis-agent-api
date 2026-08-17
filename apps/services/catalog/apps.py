from django.apps import AppConfig


class ImageryConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.services.catalog"
    label = "imagery"
    verbose_name = "影像目录（服务层）"
