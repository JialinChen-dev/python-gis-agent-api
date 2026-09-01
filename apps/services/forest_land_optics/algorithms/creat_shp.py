"""forest_land_optics 参照矢量（林地破坏）——委托 foundation.geo.ref_vector 集中实现。

统一走 Django settings 的 spatial 库连接（不再各自直连/读环境变量），
查询条件与产物（重投影到 TIF CRS 的 shapefile）与原实现一致。
"""
from apps.foundation.geo.ref_vector import query_ref_vector, write_ref_vector

MODEL_TYPE = "林地破坏"


def create_shp(uniqid, tif_path, out_shp, Areaname):
    gdf = query_ref_vector(MODEL_TYPE, province=uniqid, area_name=Areaname, tif_path=tif_path)
    return write_ref_vector(gdf, tif_path, out_shp)
