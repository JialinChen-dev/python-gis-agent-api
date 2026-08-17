from django.apps import AppConfig


class CoreConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.foundation"
    label = "core"
    verbose_name = "基础设施层"

    def ready(self):
        import apps.foundation.tasks.celery