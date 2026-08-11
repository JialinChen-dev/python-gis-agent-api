import os

import numpy as np
import rasterio
import geopandas as gpd
import scipy.ndimage as ndi
from scipy.spatial import ConvexHull, Delaunay
from shapely.geometry import Point, Polygon
from shapely.ops import unary_union


def _otsu_threshold(values, bins=256):
    """大津法自适应阈值：最大化类间方差。

    参照 OpenCV cv.threshold(THRESH_OTSU)（https://docs.opencv.org/4.x/d7/d4d/tutorial_py_thresholding.html）
    与 scikit-image threshold_otsu 的直方图实现思路。
    """
    hist, bin_edges = np.histogram(values, bins=bins)
    bin_centers = (bin_edges[:-1] + bin_edges[1:]) / 2.0
    hist = hist.astype(np.float64)
    total = hist.sum()
    if total <= 0:
        return float(values.mean())
    prob = hist / total
    cum_q = np.cumsum(prob)
    cum_m = np.cumsum(bin_centers * prob)
    total_mean = cum_m[-1]
    q1 = cum_q[:-1]
    q2 = 1.0 - q1
    with np.errstate(divide="ignore", invalid="ignore"):
        mean1 = np.divide(cum_m[:-1], q1, out=np.zeros_like(cum_m[:-1]), where=q1 > 0)
        mean2 = np.divide(
            total_mean - cum_m[:-1], q2, out=np.zeros_like(cum_m[:-1]), where=q2 > 0
        )
        var_between = q1 * q2 * (mean1 - mean2) ** 2
    return float(bin_centers[int(np.argmax(var_between))])


def _adaptive_threshold(aod, valid_mask, percentile=90):
    """自适应阈值 = max(大津阈值, 分位数)，兼顾双峰/单峰分布与不同影像亮度。"""
    values = aod[valid_mask]
    th_otsu = _otsu_threshold(values)
    th_percentile = float(np.percentile(values, percentile))
    return max(th_otsu, th_percentile)


def _concave_hull(points, alpha_px):
    """基于 Delaunay 三角网的 alpha-shape 凹包。

    保留三条边长均不超过 alpha_px 的三角形再求并集，
    得到贴合点云实际轮廓的凹多边形。退化时返回 None（由调用方回退凸包）。
    """
    pts = np.unique(points, axis=0)
    if len(pts) < 3:
        return None
    tri = Delaunay(pts)
    keep = []
    for simplex in tri.simplices:
        p0, p1, p2 = pts[simplex]
        d01 = np.hypot(p0[0] - p1[0], p0[1] - p1[1])
        d12 = np.hypot(p1[0] - p2[0], p1[1] - p2[1])
        d20 = np.hypot(p2[0] - p0[0], p2[1] - p0[1])
        if max(d01, d12, d20) <= alpha_px:
            keep.append(Polygon([p0, p1, p2]))
    if not keep:
        return None
    poly = unary_union(keep)
    if poly.is_empty or poly.geom_type == "GeometryCollection":
        return None
    return poly


def _region_polygon(lons, lats, concavity=None):
    """区域轮廓多边形。

    concavity 为 None/0 时使用凸包（参照 scipy.spatial.ConvexHull）；
    否则使用 alpha-shape 凹包，值越小轮廓越贴合实际污染形状。
    """
    pts = np.column_stack((lons, lats))
    try:
        if len(pts) < 3:
            return Point(float(pts[0][0]), float(pts[0][1]))
        if concavity:
            poly = _concave_hull(pts, concavity)
            if poly is not None:
                return poly
        hull = ConvexHull(pts)
        return Polygon(pts[hull.vertices])
    except Exception:
        return Point(float(lons.mean()), float(lats.mean()))


def detect_pollution_regions(aod, transform, min_area=80, percentile=90, concavity=None):
    """检测大气污染区域。

    流程（全部参照流行开源实现）：
      1. 有效像元掩膜（AOD > 0）
      2. 自适应阈值（Otsu + 分位数回退）—— OpenCV THRESH_OTSU
      3. 形态学开/闭运算去噪 —— scipy.ndimage.binary_opening/binary_closing
      4. 8 连通域标记 —— scipy.ndimage.label（等价 skimage.measure.label）
      5. 区域统计：AOD 加权质心（污染质量中心）、面积、均值/最大值、轮廓多边形

    concavity: 轮廓贴合度（像素边长阈值，None/0 使用凸包，越小越贴合实际形状）。

    返回: (ids, areas, means, maxs, clons, clats, polys, threshold)
    """
    valid_mask = (aod > 0) & np.isfinite(aod)
    if not valid_mask.any():
        raise ValueError("No valid AOD data found.")

    threshold = _adaptive_threshold(aod, valid_mask, percentile)
    mask = valid_mask & (aod >= threshold)
    mask = ndi.binary_opening(mask, iterations=1)
    mask = ndi.binary_closing(mask, iterations=1)

    structure = ndi.generate_binary_structure(2, 2)
    labels, n = ndi.label(mask, structure=structure)
    if n == 0:
        raise ValueError(f"未检测到污染区域 (自适应阈值={threshold:.4f})")

    px = max(abs(transform[0]), abs(transform[4]))
    alpha_px = concavity * px if concavity else None

    ids, areas, means, maxs = [], [], [], []
    clons, clats, polys = [], [], []
    for i in range(1, n + 1):
        rows, cols = np.where(labels == i)
        area = rows.size
        if area < min_area:
            continue
        lons = transform[2] + cols * transform[0]
        lats = transform[5] + rows * transform[4]
        vals = aod[rows, cols]
        clon = float(np.average(lons, weights=vals))
        clat = float(np.average(lats, weights=vals))
        ids.append(i)
        areas.append(area)
        means.append(float(vals.mean()))
        maxs.append(float(vals.max()))
        clons.append(clon)
        clats.append(clat)
        polys.append(_region_polygon(lons, lats, alpha_px))

    if not ids:
        raise ValueError(f"未检测到满足最小面积的污染区域 (min_area={min_area})")

    return ids, areas, means, maxs, clons, clats, polys, threshold


def Atmos2shp(tif_path, output_folder, output_name=None, min_area=80, percentile=90, concavity=None):
    """大气污染区域检测并输出矢量。

    concavity: 轮廓贴合度（像素边长阈值，None/0 使用凸包，越小越贴合实际形状）。

    返回: {"regions": 区域多边形 shp 路径, "centers": AOD 加权质心点 shp 路径, "threshold": 阈值}
    """
    if not os.path.isfile(tif_path):
        raise FileNotFoundError(f"The file at path '{tif_path}' does not exist or is not a file.")

    with rasterio.open(tif_path) as src:
        aod = src.read(1).astype(np.float64)
        crs = src.crs.wkt
        transform = src.transform

    ids, areas, means, maxs, clons, clats, polys, threshold = detect_pollution_regions(
        aod, transform, min_area=min_area, percentile=percentile, concavity=concavity
    )

    file_name = output_name if output_name else os.path.splitext(os.path.basename(tif_path))[0]
    os.makedirs(output_folder, exist_ok=True)

    regions_path = os.path.join(output_folder, f"{file_name}_regions.shp")
    centers_path = os.path.join(output_folder, f"{file_name}_centers.shp")

    regions_gdf = gpd.GeoDataFrame(
        {
            "id": ids,
            "area_px": areas,
            "mean_aod": means,
            "max_aod": maxs,
            "center_lon": clons,
            "center_lat": clats,
        },
        geometry=polys,
        crs=crs,
    )
    centers_gdf = gpd.GeoDataFrame(
        {
            "id": ids,
            "area_px": areas,
            "mean_aod": means,
            "max_aod": maxs,
        },
        geometry=[Point(lon, lat) for lon, lat in zip(clons, clats)],
        crs=crs,
    )

    regions_gdf.to_file(regions_path)
    centers_gdf.to_file(centers_path)

    return {"regions": regions_path, "centers": centers_path, "threshold": threshold}
