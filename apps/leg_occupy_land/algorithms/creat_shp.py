import os
import geopandas as gpd
from shapely.geometry import Polygon
from shapely.wkt import loads
import rasterio
import urllib.parse
from rasterio.transform import from_origin
from apps.foundation.geo.raster import tif_bounds_wkt_4326

try:
    import psycopg2
    _HAS_PSYCOPG2 = True
except ImportError:
    _HAS_PSYCOPG2 = False


def _get_pg_conn():
    if not _HAS_PSYCOPG2:
        raise RuntimeError("psycopg2 未安装，PG 连接不可用")
    host = os.environ.get("PG_HOST", "localhost")
    port = int(os.environ.get("PG_PORT", "5432"))
    dbname = os.environ.get("PG_NAME", "spatial_db")
    user = os.environ.get("PG_USER", "postgres")
    password = os.environ.get("PG_PASSWORD")
    if not password:
        raise RuntimeError("PG_PASSWORD 环境变量未设置")
    return psycopg2.connect(
        dbname=dbname,
        user=user,
        password=password,
        host=host,
        port=port,
        options="-c client_encoding=UTF8",
    )


def create_shp(uniqid, area_name, tif_path, out_shp):
    dbConn = _get_pg_conn()
    cursor = dbConn.cursor()
    conditions = ["sf.model_type = '耕地占用'"]
    params = []
    if uniqid:
        conditions.append("cv.province = %s")
        params.append(uniqid)
    if area_name:
        conditions.append("cv.name = %s")
        params.append(area_name)
    extent_wkt = tif_bounds_wkt_4326(tif_path)
    if extent_wkt:
        conditions.append("ST_Intersects(ST_SetSRID(sf.geom::geometry, 4326), ST_GeomFromText(%s, 4326))")
        params.append(extent_wkt)
    sql = "SELECT sf.geom AS geom_text FROM s_features sf INNER JOIN common_user_vectors cv ON cv.uniqid = sf.uniqid WHERE " + " AND ".join(conditions)
    cursor.execute(sql, params)
    results = cursor.fetchall()
    if not results:
        cond_desc = "; ".join(
            f"{name}={value!r}" for name, value in zip(("province", "name"), params)
        )
        raise RuntimeError(
            f"参照数据为空: model_type='耕地占用', 查询条件: {cond_desc or '无(全表)'}。"
            "请通过 `manage.py insert_pg_data` 导入参照数据，或检查 province/area_name 参数是否与导入数据完全一致"
        )
    print(f"从空间库获取参照矢量 {len(results)} 条")
    ploygonlist = list()
    for row in results:
        ploygonlist.append(row[0])
    cursor.close()
    dbConn.close()
    geometry_series = gpd.GeoSeries([loads(polygon_str) for polygon_str in ploygonlist])
    gdf = gpd.GeoDataFrame(geometry=geometry_series)
    gdf.set_crs(crs='EPSG:4326', inplace=True)
    output_path = os.path.join(os.path.dirname(out_shp), '_temp_wgs84.shp')
    gdf.to_file(output_path)
    gdf = gpd.read_file(output_path)

    with rasterio.open(tif_path) as src:
        tif_crs = src.crs.wkt
        print(f"TIF CRS: {tif_crs}")
    gdf_transformed = gdf.to_crs(crs=tif_crs)
    output_shapefile_path = out_shp
    gdf_transformed.to_file(output_shapefile_path)
    src.close()
    return out_shp
