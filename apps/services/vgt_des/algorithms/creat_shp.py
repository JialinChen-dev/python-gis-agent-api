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


def create_shp(uniqid,Areaname,tif_path,out_shp):
        dbConn = psycopg2.connect(
        dbname=os.environ.get("PG_NAME", "spatial_db"),
        user=os.environ.get("PG_USER", "postgres"),
        password=os.environ.get("PG_PASSWORD", "postgres"),
        host=os.environ.get("PG_HOST", "localhost"),
        port=int(os.environ.get("PG_PORT", "5432")),
        options="-c client_encoding=UTF8"
        )
        cursor = dbConn.cursor()
        # 找出对应的uuid
        # uniqid = '18f882917080451aa5feffc011500963'
        # 查询POLYGON类型的字段  SELECT students.name, scores.score
        #     FROM students
        #     INNER JOIN scores ON students.id = scores.id
        #     WHERE scores.subject = 'Math'
        # encoded_province_name = urllib.parse.quote(uniqid)
        conditions = ["sf.model_type = '草地破坏'"]
        params = []
        if uniqid:
            conditions.append("cv.province = %s")
            params.append(uniqid)
        if Areaname:
            conditions.append("cv.name = %s")
            params.append(Areaname)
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
                f"参照数据为空: model_type='草地破坏', 查询条件: {cond_desc or '无(全表)'}。"
                "请通过 `manage.py insert_pg_data` 导入参照数据，或检查 province/areaname 参数是否与导入数据完全一致"
            )
        print(f"从空间库获取参照矢量 {len(results)} 条")
        ploygonlist = list()
        for row in results:
            ploygonlist.append(row[0])  # 这里的row[0]是POLYGON字段的值
        ##########关闭数据库
        cursor.close()
        dbConn.close()
        # 创建GeoDataFrame
        # 将每个POLYGON数据字符串转换为shapely的几何对象，并创建GeoSeries
        geometry_series = gpd.GeoSeries([loads(polygon_str) for polygon_str in ploygonlist])
        # 创建GeoDataFrame，将几何对象列设置为'geometry'
        gdf = gpd.GeoDataFrame(geometry=geometry_series)
        gdf.set_crs(crs='EPSG:4326', inplace=True)
        # 定义输出文件路径和名称，将其替换为你想要保存的实际路径和文件名
        output_path = os.path.join(os.path.dirname(out_shp), 'test.shp')
        gdf.to_file(output_path)
        gdf = gpd.read_file(output_path)

        # 读取TIF栅格影像并获取其CRS
        # tif_path = fr'D:\2023_QY_RS\Code\Python\Aerospace_academy\Process_LEG_Occupy_Land\CLIP_TEST.tif'
        with rasterio.open(tif_path) as src:
                tif_crs= src.crs.wkt
                print(f"TIF CRS: {tif_crs}")
        # 将Shapefile转换到TIF影像的CRS
        gdf_transformed = gdf.to_crs(crs=tif_crs)
        # # 如果需要，保存转换后的Shapefile
        output_shapefile_path = out_shp
        gdf_transformed.to_file(output_shapefile_path)
        src.close()
        return out_shp
# create_shp('内蒙古自治区','Grass_NM_2020',r'/mnt/srcdata/model_data/test_tif/VGT_DES/Clip_20240906_sentinel2.tif','out.shp')
