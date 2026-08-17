# -*- coding: utf-8 -*-
"""water_auto 模块外部参照：从 spatial 库 s_features / common_user_vectors 提取矢量参照。

与其它 6 个 PG 参照模块（leg_ena 等）共用同一套表结构与查询约定：
  - s_features.uniqid 关联 common_user_vectors.uniqid
  - s_features.geom 为 TEXT 存 WKT（EPSG:4326）
  - 按 model_type + (province/name) 精确匹配；参照为空时抛异常提示导入

本模块取代原先的硬编码文件参照（WATER_AUTO_WATERBODY_PATH / WATER_AUTO_HAB_SHP_PATH）：
  - 水体掩膜（CHI/TSS/SD/ZD）：把掩膜矢量栅格化到输入影像网格上，非水体像元置零
  - 水华真实值（WBI）：重投影到输入影像坐标系后写临时 shp，供真值叠加描边
"""
import psycopg2
import geopandas as gpd
from django.conf import settings
from shapely.wkt import loads as wkt_loads
import rasterio
from rasterio import features as rio_features
from apps.foundation.geo.raster import tif_bounds_wkt_4326


# water_auto 使用的参照 model_type（导入命令：manage.py insert_pg_data geojson --model-type <值> ...）
WATER_MASK_MODEL_TYPE = "水体掩膜"      # CHI/TSS/SD/ZD 水体掩膜
HAB_MODEL_TYPE = "水华真实值"           # WBI 水华真实值


def _get_pg_conn():
    cfg = settings.DATABASES["spatial"]
    return psycopg2.connect(
        dbname=cfg["NAME"],
        user=cfg["USER"],
        password=cfg["PASSWORD"],
        host=cfg["HOST"],
        port=int(cfg["PORT"]),
        options="-c client_encoding=UTF8",
    )


def query_mask_gdf(model_type, province=None, name=None, tif_bounds_wkt=None):
    """查询 spatial 库参照矢量，返回 EPSG:4326 GeoDataFrame。参照为空抛 RuntimeError。

    tif_bounds_wkt: 可选的 WKT POLYGON（EPSG:4326），传入时仅返回与之相交（tif 范围内）的参照。
    """
    conn = _get_pg_conn()
    try:
        cur = conn.cursor()
        conditions = ["sf.model_type = %s"]
        params = [model_type]
        if province:
            conditions.append("cv.province = %s")
            params.append(province)
        if name:
            conditions.append("cv.name = %s")
            params.append(name)
        if tif_bounds_wkt:
            conditions.append("ST_Intersects(ST_SetSRID(sf.geom::geometry, 4326), ST_GeomFromText(%s, 4326))")
            params.append(tif_bounds_wkt)
        sql = (
            "SELECT sf.geom FROM s_features sf "
            "INNER JOIN common_user_vectors cv ON cv.uniqid = sf.uniqid "
            "WHERE " + " AND ".join(conditions)
        )
        cur.execute(sql, params)
        rows = cur.fetchall()
        cur.close()
    finally:
        conn.close()

    if not rows:
        cond = "; ".join(
            f"{k}={v!r}" for k, v in (
                ("model_type", model_type), ("province", province), ("name", name)
            ) if v
        )
        raise RuntimeError(
            f"参照数据为空: {cond or '无(全表)'}。"
            f"请通过 `manage.py insert_pg_data geojson --model-type {model_type} --province ... --name ...` 导入，"
            "或检查 province/name 参数是否与导入数据完全一致"
        )

    geoms = []
    for (geom_text,) in rows:
        geom = wkt_loads(geom_text)
        if not geom.is_valid:
            geom = geom.buffer(0)
        geoms.append(geom)
    return gpd.GeoDataFrame(geometry=geoms, crs="EPSG:4326")


def rasterize_mask_to_tif(ref_tif_path, out_mask_tif, model_type, province=None, name=None,
                          all_touched=None):
    """把掩膜矢量栅格化到参照 tif（输入影像裁剪后）的网格，写出水体=1/非水=0 掩膜 tif。

    返回掩膜 tif 路径。掩膜与参照 tif 严格同网格，保证 `结果数组 * 掩膜数组` 逐元素对齐。
    all_touched：是否把与矢量相交的边界像元也置 1（True 偏保守、False 更精确仅中心在内）；
    默认 None 读取 settings.WATER_AUTO_MASK_ALL_TOUCHED（缺省 False），可传参覆盖。
    """
    from django.conf import settings as dj_settings
    if all_touched is None:
        # 默认 True：与原实现一致（边界像元相交即烧录，细水体不丢）；可通过 settings 调低精度权衡
        all_touched = getattr(dj_settings, "WATER_AUTO_MASK_ALL_TOUCHED", True)

    gdf = query_mask_gdf(model_type, province, name, tif_bounds_wkt=tif_bounds_wkt_4326(ref_tif_path))
    with rasterio.open(ref_tif_path) as src:
        transform = src.transform
        height, width = src.height, src.width
        crs = src.crs

    gdf_t = gdf.to_crs(crs)
    mask = rio_features.rasterize(
        [(geom, 1) for geom in gdf_t.geometry],
        out_shape=(height, width),
        transform=transform,
        fill=0,
        dtype="float32",
        all_touched=all_touched,
    )
    with rasterio.open(
        out_mask_tif, "w",
        driver="GTiff", height=height, width=width, count=1,
        dtype="float32", crs=crs, transform=transform,
    ) as dst:
        dst.write(mask, 1)
    return out_mask_tif


def rasterize_refine_vector(refine_vector, ref_tif_path, out_mask_tif, all_touched=True):
    """任务级覆写：VLM 精修后的参照矢量面（GeoJSON）栅格化到输入影像网格，覆写掩膜 tif。

    与 rasterize_mask_to_tif 同网格/同参数，保证 `结果数组 * 掩膜数组` 逐元素对齐；
    精修面覆盖的是漏加/多余面，本机几何由 VLM 精修链路生成。
    """
    from apps.foundation.geo.ref_vector import refine_vector_to_gdf
    import rasterio.features as rio_features

    gdf = refine_vector_to_gdf(refine_vector, ref_tif_path)  # EPSG:4326
    with rasterio.open(ref_tif_path) as src:
        transform = src.transform
        height, width = src.height, src.width
        crs = src.crs
    gdf_t = gdf.to_crs(crs)
    mask = rio_features.rasterize(
        [(geom, 1) for geom in gdf_t.geometry],
        out_shape=(height, width),
        transform=transform,
        fill=0,
        dtype="float32",
        all_touched=all_touched,
    )
    with rasterio.open(
        out_mask_tif, "w",
        driver="GTiff", height=height, width=width, count=1,
        dtype="float32", crs=crs, transform=transform,
    ) as dst:
        dst.write(mask, 1)
    return out_mask_tif


def write_hab_shp(model_type, out_shp, target_crs, province=None, name=None, tif_bounds_wkt=None):
    """把参照矢量重投影到目标坐标系并写为 shapefile（WBI 真值叠加描边用）。"""
    gdf = query_mask_gdf(model_type, province, name, tif_bounds_wkt=tif_bounds_wkt)
    gdf_t = gdf.to_crs(crs=target_crs)
    gdf_t.to_file(out_shp, encoding="utf-8")
    return out_shp
