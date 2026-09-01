"""leg_occupy_land 参照矢量（耕地占用）——委托 foundation.geo.ref_vector 集中实现。

统一走 Django settings 的 spatial 库连接（不再各自直连/读环境变量），
查询条件与产物（重投影到 TIF CRS 的 shapefile）与原实现一致。
"""
from apps.foundation.geo.ref_vector import query_ref_vector, write_ref_vector

MODEL_TYPE = "耕地占用"


def create_shp(uniqid, area_name, tif_path, out_shp):
    gdf = query_ref_vector(MODEL_TYPE, province=uniqid, area_name=area_name, tif_path=tif_path)
    return write_ref_vector(gdf, tif_path, out_shp)
