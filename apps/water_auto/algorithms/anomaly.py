# -*- coding: utf-8 -*-
"""water_auto 含量异常区域 geojson 生成助手。

统计式异常：对反演结果栅格的有效像元（>0，水体掩膜外为 0）计算均值/标准差，
异常 = 高于 mean + k*std（SD 透明度则为低于 mean - k*std），
将异常像元二值化 → 栅格转矢量 → 过滤 min_polygon 以下小图斑 → 输出 EPSG:4326 geojson。

WBI（水华）的结果栅格只是水华真值描边叠加（3 波段 RGB 边界线，无统计反演值），
因此直接用 spatial 库参照真值多边形（hab_from_pg.shp）重投影为 4326 geojson。

注意：统计式异常（mean±k*std）在异常像元占比过大时（如藻华覆盖大部分水面），
均值/方差被污染，阈值会越过异常值本身导致结果为空——这是该方法的固有局限，
详见 docs/接口测试请求指南.md。
"""
import json
import os

import numpy as np
from osgeo import gdal, ogr, osr

# 各算法的异常方向：含量/指数越高越异常（high）；SD 透明度越低越异常（low）
ANOMALY_DIRECTION = {
    "CHI": "high",
    "TSS": "high",
    "SD": "low",
    "ZD": "high",
    "HUANG": "high",
}
# 统计阈值系数：mean + k*std
ANOMALY_K = 2.0
# 有效像元太少时视为无异常，防止极小水域的噪声被统计放大
_MIN_VALID_PIXELS = 100


def _srs_4326():
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(4326)
    # GDAL 3 默认按权威轴序（lat,lon），这里显式切回传统 GIS 轴序（lon,lat），
    # 保证 Transform 输出与 ExportToJson/面积量算一致（仓库 algo_chi.py 同款写法）。
    srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    return srs


def _empty_feature_collection(geojson_path):
    with open(geojson_path, "w", encoding="utf-8") as f:
        json.dump({"type": "FeatureCollection", "features": []}, f, ensure_ascii=False)
    return geojson_path


def _utm_epsg(lon, lat):
    """由经纬度质心估算 UTM 投影 EPSG（北/南半球分开），用于以平方米量算图斑面积。"""
    zone = max(1, min(60, int((lon + 180) / 6) + 1))
    return 32600 + zone if lat >= 0 else 32700 + zone


def generate_abnormal_geojson(result_tif, geojson_path, min_polygon=500,
                              direction="high", k=ANOMALY_K):
    """从反演结果栅格生成含量异常区域 geojson（EPSG:4326）。返回 geojson_path。"""
    ds = gdal.Open(result_tif, gdal.GA_ReadOnly)
    if ds is None:
        return _empty_feature_collection(geojson_path)

    band = ds.GetRasterBand(1)
    arr = band.ReadAsArray().astype(np.float64)
    nodata = band.GetNoDataValue()

    # 有效像元：有限、非 nodata、>0（非水体为 0，天然排除）
    sel = np.isfinite(arr)
    if nodata is not None:
        sel &= arr != nodata
    sel &= arr > 0
    valid = arr[sel]
    if valid.size < _MIN_VALID_PIXELS:
        ds = None
        return _empty_feature_collection(geojson_path)

    mean = float(valid.mean())
    std = float(valid.std())
    if std <= 1e-9:
        ds = None
        return _empty_feature_collection(geojson_path)

    if direction == "low":
        binary = (arr < mean - k * std) & sel
    else:
        binary = (arr > mean + k * std) & sel
    if not binary.any():
        ds = None
        return _empty_feature_collection(geojson_path)

    projection = ds.GetProjection()
    if not projection:
        # 无投影无法得到有效地理坐标，返回空结果
        ds = None
        return _empty_feature_collection(geojson_path)

    src_srs = osr.SpatialReference()
    src_srs.ImportFromWkt(projection)
    src_srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    dst_srs = _srs_4326()
    to_4326 = osr.CoordinateTransformation(src_srs, dst_srs)

    # 只对异常像元的包围盒子窗做矢量化，避免整幅 Polygonize 产生海量背景要素
    ys, xs = np.nonzero(binary)
    min_y, max_y, min_x, max_x = int(ys.min()), int(ys.max()), int(xs.min()), int(xs.max())
    sub = binary[min_y:max_y + 1, min_x:max_x + 1].astype(np.uint8)

    geo = ds.GetGeoTransform()
    sub_geo = (geo[0] + min_x * geo[1], geo[1], geo[2],
               geo[3] + min_y * geo[5], geo[4], geo[5])

    mem = gdal.GetDriverByName("MEM").Create("", sub.shape[1], sub.shape[0], 1, gdal.GDT_Byte)
    mem.SetGeoTransform(sub_geo)
    mem.SetProjection(projection)
    mem.GetRasterBand(1).WriteArray(sub)

    mem_ds = ogr.GetDriverByName("Memory").CreateDataSource("abnormal")
    layer = mem_ds.CreateLayer("abnormal", srs=src_srs, geom_type=ogr.wkbPolygon)
    fld = ogr.FieldDefn("Value", ogr.OFTInteger)
    layer.CreateField(fld)
    gdal.Polygonize(mem.GetRasterBand(1), None, layer, 0, ["8CONNECTED=8"])

    # 按 UTM 带缓存坐标变换，避免逐要素重建 SRS
    _utm_ct_cache = {}

    def _utm_ct(epsg):
        if epsg not in _utm_ct_cache:
            srs = osr.SpatialReference()
            srs.ImportFromEPSG(epsg)
            srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
            _utm_ct_cache[epsg] = osr.CoordinateTransformation(dst_srs, srs)
        return _utm_ct_cache[epsg]

    features = []
    for feat in layer:
        if feat.GetField("Value") != 1:
            feat = None
            continue
        geom = feat.GetGeometryRef().Clone()
        geom.Transform(to_4326)
        cx, cy = geom.Centroid().GetX(), geom.Centroid().GetY()
        geom_area = geom.Clone()
        geom_area.Transform(_utm_ct(_utm_epsg(cx, cy)))
        area = geom_area.GetArea()
        if area < min_polygon:
            geom = None
            geom_area = None
            feat = None
            continue
        features.append({
            "type": "Feature",
            "properties": {"Value": 1, "area_m2": round(area, 1)},
            "geometry": json.loads(geom.ExportToJson()),
        })
        geom = None
        geom_area = None
        feat = None

    mem = None
    mem_ds = None
    ds = None

    with open(geojson_path, "w", encoding="utf-8") as f:
        json.dump({"type": "FeatureCollection", "features": features}, f, ensure_ascii=False)
    return geojson_path


def hab_truth_to_geojson(out_dir, geojson_path):
    """WBI 专用：把 spatial 库水华真值参照（hab_from_pg.shp）重投影为 EPSG:4326 geojson。"""
    import geopandas as gpd

    shp_path = None
    for root, _, files in os.walk(out_dir):
        if "hab_from_pg.shp" in files:
            shp_path = os.path.join(root, "hab_from_pg.shp")
            break
    if shp_path is None:
        return _empty_feature_collection(geojson_path)
    try:
        gdf = gpd.read_file(shp_path)
        if gdf.crs is None:
            raise RuntimeError(f"水华真值参照 {shp_path} 缺少 CRS，无法重投影为 geojson")
        gdf.to_crs("EPSG:4326").to_file(geojson_path, driver="GeoJSON")
    except Exception:
        return _empty_feature_collection(geojson_path)
    return geojson_path
