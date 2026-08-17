from django.apps import AppConfig


class WaterAutoConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.services.water_auto"
    verbose_name = "水质自动反演"
