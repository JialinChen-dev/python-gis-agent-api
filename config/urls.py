from django.contrib import admin
from django.urls import include, path
from django.apps import apps

urlpatterns = [
    path("admin/", admin.site.urls),
]

for app_config in apps.get_app_configs():
    if not app_config.name.startswith("apps."):
        continue
    try:
        __import__(f"{app_config.name}.urls", fromlist=["urlpatterns"])
    except (ImportError, ModuleNotFoundError):
        continue
    module_name = app_config.name.split(".")[-1]
    urlpatterns.append(
        path(f"api/v1/{module_name}/", include(f"{app_config.name}.urls"))
    )

