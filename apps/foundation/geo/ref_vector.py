"""参照矢量面公共操作（供 VLM 矢量面精修与任务级覆写共用）。

背景：6 个 PG 参照模块（clip_connectfunc / forest_land_optics / leg_ena /
leg_occupy_land / leg_tsm / vgt_des）+ water_auto 的参照矢量面全部来自 PostGIS
`spatial` 库 `s_features`（uniqid + model_type + geom WKT）+ `common_user_vectors`
（uniqid + province + name），按 model_type 精确匹配 + province/name + 与影像范围相交过滤。

本模块提供：
- `query_ref_vector`      从 PG 查询与影像相交的参照面，返回 EPSG:4326 GeoDataFrame
- `write_ref_vector`      GDF 重投影到 TIF CRS 写 shapefile（复刻 creat_shp.py 逻辑）
- `refine_vector_to_gdf`  解析任务级精修面（GeoJSON FeatureCollection 字符串）→ GDF
- `REF_MODEL_TYPES`       模块 → model_type 映射（VLM 精修触发查询用）
"""

import logging

import geopandas as gpd
import psycopg2
import rasterio
from django.conf import settings
from shapely.geometry import shape
from shapely.wkt import loads

from apps.foundation.geo.raster import tif_bounds_wkt_4326

logger = logging.getLogger(__name__)

# 模块 → PG s_features.model_type（与各模块 creat_shp.py 写死的字符串保持一致）
REF_MODEL_TYPES = {
    "leg_ena": "河湖水面侵占",
    "forest_land_optics": "林地破坏",
    "leg_occupy_land": "耕地占用",
    "leg_tsm": "非法排污",
    "clip_connectfunc": "水资源过度开发",
    "vgt_des": "草地破坏",
    "water_auto": "水体掩膜",
    "black_water": None,  # 无 PG 参照，走 NDWI 自动提取
}


def _db_connect():
    db = settings.DATABASES["spatial"]
    return psycopg2.connect(
        dbname=db["NAME"],
        user=db["USER"],
        password=db["PASSWORD"],
        host=db["HOST"],
        port=int(db["PORT"]),
        options="-c client_encoding=UTF8",
    )


def query_ref_vector(model_type, province=None, area_name=None, tif_path=None):
    """查询参照矢量面：按 model_type + province/name + 与影像范围相交。

    返回 EPSG:4326 GeoDataFrame（geometry 列）；无命中抛 RuntimeError（与各模块
    creat_shp.py 语义一致，保留"参照缺失即 FAILED"红线）。
    """
    conditions = ["sf.model_type = %s"]
    params = [model_type]
    if province:
        conditions.append("cv.province = %s")
        params.append(province)
    if area_name:
        conditions.append("cv.name = %s")
        params.append(area_name)
    extent_wkt = tif_bounds_wkt_4326(tif_path) if tif_path else None
    if extent_wkt:
        conditions.append("ST_Intersects(ST_SetSRID(sf.geom::geometry, 4326), ST_GeomFromText(%s, 4326))")
        params.append(extent_wkt)

    sql = (
        "SELECT sf.geom AS geom_text FROM s_features sf "
        "INNER JOIN common_user_vectors cv ON cv.uniqid = sf.uniqid "
        "WHERE " + " AND ".join(conditions)
    )
    conn = _db_connect()
    try:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            rows = cur.fetchall()
    finally:
        conn.close()

    if not rows:
        cond_desc = "; ".join(
            f"{name}={value!r}"
            for name, value in zip(("province", "area_name"), (province, area_name))
            if value
        )
        raise RuntimeError(
            f"参照数据为空: model_type={model_type!r}, 查询条件: {cond_desc or '无(仅影像相交)'}。"
            "请通过 `manage.py insert_pg_data` 导入参照数据，或检查参数是否与导入数据完全一致"
        )

    geoms = []
    for (geom_text,) in rows:
        try:
            g = loads(geom_text)
        except Exception:  # noqa: BLE001 —— 单条几何解析失败跳过，不中断整体
            logger.warning("ref_vector: 忽略非法几何 %r", geom_text[:80])
            continue
        if g is not None and not g.is_empty:
            geoms.append(g)
    if not geoms:
        raise RuntimeError(f"参照数据为空(几何解析失败): model_type={model_type!r}")
    return gpd.GeoDataFrame(geometry=geoms, crs="EPSG:4326")


def write_ref_vector(gdf_4326, tif_path, out_shp):
    """把 4326 GeoDataFrame 重投影到 TIF CRS 写 shapefile（复刻 creat_shp.py 逻辑）。

    返回 out_shp；gdf 为空抛 RuntimeError。
    """
    if gdf_4326 is None or gdf_4326.empty:
        raise RuntimeError("参照矢量面为空，无法写出")
    with rasterio.open(tif_path) as src:
        tif_crs = src.crs
    gdf_t = gdf_4326.to_crs(crs=tif_crs)
    gdf_t.to_file(out_shp)
    return out_shp


def refine_vector_to_gdf(refine_vector_geojson, tif_path, crs="EPSG:4326"):
    """解析任务级精修面（GeoJSON FeatureCollection / Polygon 字符串）→ GeoDataFrame。

    精修面存于 params.refine_vector（字符串），由 execute_algorithm 透传；算法在
    create_shp 之后用它覆写产物。crs 为解析时设定，默认 4326（调用方再重投影到 TIF）。
    非法输入抛 ValueError。
    """
    if not refine_vector_geojson:
        raise ValueError("refine_vector 为空")
    import json as _json

    try:
        data = _json.loads(refine_vector_geojson)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"refine_vector 不是合法 JSON: {exc}") from exc

    geoms = []
    if isinstance(data, dict) and data.get("type") == "FeatureCollection":
        for feat in data.get("features", []):
            geom = feat.get("geometry")
            if geom:
                try:
                    g = shape(geom)
                    if not g.is_valid:
                        g = g.buffer(0)
                    if not g.is_empty:
                        geoms.append(g)
                except Exception:  # noqa: BLE001
                    continue
    elif isinstance(data, dict) and data.get("type") in ("Polygon", "MultiPolygon"):
        try:
            g = shape(data)
            if not g.is_valid:
                g = g.buffer(0)
            if not g.is_empty:
                geoms.append(g)
        except Exception as exc:  # noqa: BLE001
            raise ValueError(f"refine_vector 几何解析失败: {exc}") from exc
    else:
        raise ValueError("refine_vector 需为 FeatureCollection 或 Polygon/MultiPolygon")

    if not geoms:
        raise ValueError("refine_vector 未解析出任何几何")
    return gpd.GeoDataFrame(geometry=geoms, crs=crs)
