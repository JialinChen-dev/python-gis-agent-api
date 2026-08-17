import os

import psycopg2
import geopandas as gpd
from django.conf import settings
from shapely.wkt import loads
import rasterio
from apps.foundation.geo.raster import tif_bounds_wkt_4326


def create_shp(uniqid, Areaname,tif_path,out_shp):
        db_config = settings.DATABASES['spatial']
        dbConn = psycopg2.connect(
        dbname=db_config['NAME'],
        user=db_config['USER'],
        password=db_config['PASSWORD'],
        host=db_config['HOST'],
        port=int(db_config['PORT']),
        options="-c client_encoding=UTF8"
        )
        cursor = dbConn.cursor()

        conditions = ["sf.model_type = '河湖水面侵占'"]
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
                f"参照数据为空: model_type='河湖水面侵占', 查询条件: {cond_desc or '无(全表)'}。"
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
        for enc in ('utf-8', 'gbk', 'gb2312'):
            try:
                gdf = gpd.read_file(output_path, encoding=enc)
                break
            except (UnicodeDecodeError, UnicodeError):
                continue
        else:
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
        return out_shp
