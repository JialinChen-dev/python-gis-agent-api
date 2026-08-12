from django.contrib.gis import admin

from .models import ImageRecord


@admin.register(ImageRecord)
class ImageRecordAdmin(admin.GISModelAdmin):
    """影像目录后台（GIS ModelAdmin 自带 OSM 地图编辑 footprint）。"""

    list_display = ["filename", "sensor", "acquisition_date", "cloud_cover", "status", "created_at"]
    list_filter = ["status", "sensor"]
    search_fields = ["filename", "file_path"]
    readonly_fields = ["created_at", "updated_at"]
