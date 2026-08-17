import os

from psycopg2 import extras
import psycopg2
import geopandas as gpd
from shapely.geometry import Polygon
from shapely.wkt import loads
import rasterio
import urllib.parse
from rasterio.transform import from_origin
from apps.foundation.geo.raster import tif_bounds_wkt_4326


def create_shp(uniqid, tif_path, out_shp, db_config=None):
    if db_config is None:
        db_config = {
            "dbname": os.environ.get("PG_NAME", "spatial_db"),
            "user": os.environ.get("PG_USER", "postgres"),
            "password": os.environ.get("PG_PASSWORD", "postgres"),
            "host": os.environ.get("PG_HOST", "localhost"),
            "port": int(os.environ.get("PG_PORT", "5432")),
        }
    dbConn = psycopg2.connect(
        dbname=db_config["dbname"],
        user=db_config["user"],
        password=db_config["password"],
        host=db_config["host"],
        port=db_config["port"],
        options="-c client_encoding=UTF8"
    )
    cursor = dbConn.cursor()
    conditions = ["sf.model_type = '水资源过度开发'"]
    params = []
    if uniqid:
        conditions.append("cv.province = %s")
        params.append(uniqid)
    extent_wkt = tif_bounds_wkt_4326(tif_path)
    if extent_wkt:
        conditions.append("ST_Intersects(ST_SetSRID(sf.geom::geometry, 4326), ST_GeomFromText(%s, 4326))")
        params.append(extent_wkt)
    sql = "SELECT sf.geom AS geom_text FROM s_features sf INNER JOIN common_user_vectors cv ON cv.uniqid = sf.uniqid WHERE " + " AND ".join(conditions)
    cursor.execute(sql, params)
    results = cursor.fetchall()
    if not results:
        cond_desc = "; ".join(
            f"{name}={value!r}" for name, value in zip(("province",), params)
        )
        raise RuntimeError(
            f"参照数据为空: model_type='水资源过度开发', 查询条件: {cond_desc or '无(全表)'}。"
            "请通过 `manage.py insert_pg_data` 导入参照数据，或检查 province 参数是否与导入数据完全一致"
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

    with rasterio.open(tif_path) as src:
        tif_crs = src.crs.wkt
        print(f"TIF CRS: {tif_crs}")

    gdf_transformed = gdf.to_crs(crs=tif_crs)
    output_shapefile_path = out_shp
    gdf_transformed.to_file(output_shapefile_path)
    return out_shp
