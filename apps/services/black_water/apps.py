from django.apps import AppConfig


class BlackWaterConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.services.black_water"
    verbose_name = "黑臭水体检测"
