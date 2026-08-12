"""影像目录（PostGIS）：影像元数据 + footprint 空间索引。

供「替代影像推荐」检索与「派发到算法工作流」使用。file_path 指向服务器上真实 TIF；
空间检索用 footprint（4326 矩形多边形，ST_Intersects）；bbox_* 四浮点供派发算法时
作为 bbox 参数（与 apps/core/raster.py tif_bounds_4326 口径一致）。
"""
from django.contrib.gis.db import models as gis_models
from django.db import models
from django.utils import timezone


class ImageRecord(models.Model):
    """一条可用的遥感影像记录。"""

    filename = models.CharField(max_length=255, help_text="文件名（不含路径）")
    file_path = models.CharField(max_length=1024, unique=True, help_text="服务器上 TIF 绝对路径")
    file_size = models.BigIntegerField(default=0)

    sensor = models.CharField(max_length=64, blank=True, default="", help_text="传感器家族（Sentinel-2/Landsat-8/9 等）")
    product_type = models.CharField(max_length=64, blank=True, default="")
    band_count = models.IntegerField(default=0)
    crs = models.CharField(max_length=64, blank=True, default="")
    width = models.IntegerField(default=0)
    height = models.IntegerField(default=0)
    dtype = models.CharField(max_length=16, blank=True, default="")
    solar_zenith = models.FloatField(null=True, blank=True)

    acquisition_date = models.DateField(null=True, blank=True, db_index=True, help_text="影像采集日期")
    cloud_cover = models.FloatField(null=True, blank=True, db_index=True, help_text="产品云量百分比 0~100")

    # 4326 地理矩形范围（minlon,minlat,maxlon,maxlat），供派发算法作 bbox
    bbox_minlon = models.FloatField(null=True, blank=True)
    bbox_minlat = models.FloatField(null=True, blank=True)
    bbox_maxlon = models.FloatField(null=True, blank=True)
    bbox_maxlat = models.FloatField(null=True, blank=True)
    footprint = gis_models.PolygonField(
        srid=4326, spatial_index=True, null=True, blank=True,
        help_text="影像范围矩形（4326），ST_Intersects 检索用",
    )

    source = models.CharField(max_length=64, blank=True, default="import")
    status = models.CharField(max_length=32, default="available", db_index=True)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "image_record"
        ordering = ["-acquisition_date"]
        indexes = [models.Index(fields=["status", "acquisition_date"])]

    def __str__(self):
        return f"{self.filename} ({self.acquisition_date or '?'})"

    @property
    def bounds_4326(self):
        """[minlon, minlat, maxlon, maxlat]；任一缺失返回 None。"""
        values = (self.bbox_minlon, self.bbox_minlat, self.bbox_maxlon, self.bbox_maxlat)
        if any(v is None for v in values):
            return None
        return [float(v) for v in values]
