"""影像本地统计（planner 「一图一策」感知工具支撑，plan §9.4 扩展）。

纯函数、无 Django 依赖（与 histogram.py / raster.py 同风格）：rasterio 窗口化
降采样（out_shape）后做三类本地计算，供 planner 感知影像质量 / 区域统计 / 光谱指数
分布，辅助算法/最小图斑/波段等影像驱动参数决策：

- `calc_quality(src_path, metric)`：云量/条带/有效像元粗评（启发式，基于降采样
  像素的亮度/白度/行均值突变/无效像元占比），输出 quality_score（0~100）；
- `calc_region_stats(src_path, bbox, refine_geojson, ...)`：区域（参照矢量面优先，
  面数超限回落 bbox 包络）内逐波段 mean/std/min/max/百分位/直方图；
- `calc_flux_index(src_path, index_type, bbox, ...)`：光谱指数（NDVI/NDWI/MNDWI/
  EVI）分布 mean/std/分位/直方图。

大图安全：out_shape 降采样走分块读取/overview，不会整幅解码进内存，<5s 内完成；
失败返回 None（调用方降级 error dict，绝不阻断主链路）。
"""
import logging
import tempfile
import shutil
from pathlib import Path

import numpy as np
import rasterio
from rasterio.enums import Resampling
from rasterio.features import rasterize
from rasterio.transform import Affine
from rasterio.warp import transform_geom

from .raster import clip_tif_to_bbox_4326
from .spectral import get_spectral_bands

logger = logging.getLogger(__name__)

DEFAULT_PERCENTILES = (5, 25, 50, 75, 95)
_DEFAULT_BINS = 16


# ---------------- 通用小工具 ----------------
def _scale_len(x: int, y: int, max_side: int):
    scale = min(1.0, max_side / max(x, y))
    return max(1, round(x * scale)), max(1, round(y * scale)), x, y


def _as_mask_nodata(arr, nodata=None):
    """(B,H,W) float32 → 全 band 有效布尔掩膜（nodata 置无效）。"""
    if nodata is not None:
        arr = np.where(arr == nodata, np.nan, arr)
    return np.isfinite(arr).all(axis=0)


def _percentile_series(vals, percentiles):
    return {str(int(p)): round(float(np.percentile(vals, p)), 6) for p in percentiles}


def _hist(vals, bins=_DEFAULT_BINS):
    hist, edges = np.histogram(vals, bins=bins)
    return [int(v) for v in hist], [float(v) for v in edges]


def _band_normalize(data):
    """逐波段 2~98 百分位拉伸到 0..1（供云/白度判别；data: (B, N)）。"""
    p2 = np.percentile(data, 2, axis=1, keepdims=True)
    p98 = np.percentile(data, 98, axis=1, keepdims=True)
    rng = np.where((p98 - p2) < 1e-9, 1.0, p98 - p2)
    return np.clip((data - p2) / rng, 0.0, 1.0)


def _valid_bounds(bbox_4326):
    """bbox 合法性（[minlon, minlat, maxlon, maxlat] 且不越界）；无效返回 None。"""
    if not bbox_4326 or len(bbox_4326) != 4:
        return None
    w, s, e, n = bbox_4326
    if not (-180 <= w <= 180 and -180 <= e <= 180 and -90 <= s <= 90 and -90 <= n <= 90):
        return None
    if w >= e or s >= n:
        return None
    return [w, s, e, n]


def _geojson_polys(refine_geojson, max_polys=20):
    """GeoJSON（FeatureCollection / Feature / Geometry / 列表）→ shapely 面列表。

    面数超 max_polys 返回 None+超限标记；逐面校验，非法面丢弃。
    Returns (polys_or_None, exceeded_bool)。
    """
    if not refine_geojson:
        return None, False
    from shapely.geometry import shape, Polygon, MultiPolygon

    raw = refine_geojson
    if isinstance(raw, dict) and raw.get("type") == "FeatureCollection":
        raw = raw.get("features") or []
    if isinstance(raw, dict) and raw.get("type") == "Feature":
        raw = [raw]
    if isinstance(raw, dict):  # Geometry / Polygon
        raw = [raw]
    if not isinstance(raw, (list, tuple)):
        return None, False
    polys = []
    for item in raw:
        try:
            if isinstance(item, dict) and item.get("type") == "Feature":
                item = item.get("geometry") or {}
            geom = shape(item)
        except Exception:  # noqa: BLE001 —— 逐面容错
            continue
        if isinstance(geom, (Polygon, MultiPolygon)):
            polys.append(geom)
    if not polys:
        return None, False
    if len(polys) > max_polys:
        return None, True
    return polys, False


def _rasterize_mask(polys_4326, src_crs, transform, tw, th):
    """4326 多边形 → 降采样栅格布尔掩膜（重投影到 src_crs 后 rasterize）。"""
    try:
        geoms = [
            transform_geom("EPSG:4326", src_crs, p.__geo_interface__)
            for p in (polys_4326 or [])
        ]
        if not geoms:
            return None
        mask = rasterize(
            geoms, out_shape=(th, tw), transform=transform,
            fill=0, default_value=1, all_touched=True,
        ).astype(bool)
        return mask
    except Exception:  # noqa: BLE001
        return None


def _poly_union_bbox(polys):
    """多个面（4326）→ 包络 bbox [w, s, e, n]（面数超限回落用）。"""
    from shapely.ops import unary_union

    return list(unary_union(polys).bounds)


# ---------------- 1) 影像质量粗评 ----------------
def calc_quality(src_path: str, metric: str = "all", max_side: int = 768,
                 max_bands: int = 8):
    """影像质量粗评（云量/条带/有效像元启发式）。

    metric ∈ {"cloud", "stripe", "valid_pixel", "all"}（大小写不敏感）。
    返回结构（按 metric 裁剪字段）：
      {"width", "height", "metric",
       "cloud_ratio"（亮白即云启发）/"stripe_ratio"（行均值突变）/
       "valid_ratio"+"nodata_ratio"+"zero_ratio",
       "quality_score"（0~100，云≤20% 且有效像元≥60% 且条带≤2% 为优）}
    失败返回 None。
    """
    try:
        with rasterio.open(src_path) as src:
            x, y = src.width, src.height
            if not x or not y:
                return None
            tw, th, x, y = _scale_len(x, y, max_side)
            nbands = min(src.count, max_bands)
            if nbands < 1:
                return None
            data = src.read(
                list(range(1, nbands + 1)), out_shape=(nbands, th, tw),
                resampling=Resampling.average,
            ).astype("float32")
            valid = _as_mask_nodata(data, src.nodata)
    except Exception:  # noqa: BLE001
        logger.warning("calc_quality: 读取 %s 失败", src_path, exc_info=True)
        return None

    total = max(tw * th, 1)
    valid_ratio = float(valid.sum()) / total
    out = {
        "width": x, "height": y, "metric": metric,
        "valid_ratio": round(valid_ratio, 4),
        "nodata_ratio": round(1.0 - valid_ratio, 4),
    }
    if metric.lower() in ("valid_pixel", "all"):
        zero = (data == 0).all(axis=0) & valid
        out["zero_ratio"] = round(float(zero.sum()) / total, 4)
    if metric.lower() in ("stripe", "all"):
        band = data[0]
        row_mean = np.nanmean(np.where(np.isfinite(band), band, np.nan), axis=1)
        d = np.abs(np.diff(row_mean))
        d = d[np.isfinite(d)]
        if d.size > 3:
            med = float(np.median(d))
            mad = float(np.median(np.abs(d - med))) or 1e-9
            thr = med + 6.0 * mad
            out["stripe_ratio"] = round(float((d > thr).sum()) / max(d.size, 1), 4)
        else:
            out["stripe_ratio"] = 0.0
    if metric.lower() in ("cloud", "all"):
        if nbands >= 3 and valid.sum() >= 100:
            fdata = data[:, valid]
            nrm = _band_normalize(fdata)
            brightness = nrm.mean(axis=0)
            contrast = nrm.max(axis=0) - nrm.min(axis=0)
            cloud = ((brightness > 0.8) & (contrast < 0.25)).mean()
            out["cloud_ratio"] = round(float(cloud), 4)
        else:
            out["cloud_ratio"] = 0.0
    out["quality_score"] = _quality_score(out)
    return out


def _quality_score(out) -> float:
    """质量分（0~100）：云≤20% 权重 0.4、有效像元≥60% 权重 0.4、条带≤2% 权重 0.2。"""
    cloud = out.get("cloud_ratio", 0.0)
    valid = out.get("valid_ratio", 1.0)
    stripe = out.get("stripe_ratio", 0.0)
    c_ok = 1.0 if cloud <= 0.20 else max(0.0, 1.0 - (cloud - 0.20) / 0.60)
    v_ok = 1.0 if valid >= 0.60 else max(0.0, valid / 0.60)
    s_ok = 1.0 if stripe <= 0.02 else max(0.0, 1.0 - stripe / 0.10)
    return round(100.0 * (0.4 * c_ok + 0.4 * v_ok + 0.2 * s_ok), 1)


# ---------------- 2) 区域统计 ----------------
def calc_region_stats(src_path: str, bbox_4326=None, refine_geojson=None, *,
                      max_polys: int = 20, max_side: int = 1024, max_bands: int = 6,
                      bands=None, percentiles=DEFAULT_PERCENTILES, bins=_DEFAULT_BINS):
    """区域内逐波段统计（参照矢量面优先；面数超限/只给 bbox → 按 bbox；都无 → 全片）。

    返回结构：
      {"region": {"kind": "refine_geojson"|"bbox"|"full", "note": 说明,
                  "polygon_count", "bbox_4326", "region_ratio"},
       "bands": [{"index": 1-based, "min","max","mean","std",
                  "percentiles": {p: v}, "histogram": [...], "edges": [...],
                  "valid_pixels"}]}
    失败返回 None。
    """
    polys, exceeded = _geojson_polys(refine_geojson, max_polys=max_polys)
    region_kind = "full"
    region_note = "整幅"
    region_polys = None
    region_bbox = None
    if polys is not None:
        region_kind = "refine_geojson"
        region_polys = polys
        region_note = f"{len(polys)} 个参照面（已确认区域）"
    elif exceeded:
        # 面数超限 → bbox 包络（无法全量矢量化统计）
        bbox = _poly_union_bbox(_geojson_polys(refine_geojson, max_polys=10**9)[0])
        region_kind = "bbox"
        region_bbox = bbox
        region_note = "参照面数超限，回落面集包络 bbox"
    elif (b := _valid_bounds(bbox_4326)) is not None:
        region_kind = "bbox"
        region_bbox = b
        region_note = "指定 bbox"
    # 缺省：region_polys/bbox 均为空 → 整幅统计（region_kind="full"）

    try:
        with rasterio.open(src_path) as src:
            x, y = src.width, src.height
            if not x or not y:
                return None
            if src.crs is None and (region_bbox or region_polys):
                return None  # 无 CRS 无法做区域配准
            tw, th, x, y = _scale_len(x, y, max_side)
            if bands:
                band_inds = [int(b) for b in bands if isinstance(b, (int, float)) and 1 <= int(b) <= src.count]
            else:
                band_inds = list(range(1, min(src.count, max_bands) + 1))
            if not band_inds:
                return None
            new_transform = src.transform * Affine.scale(x / tw, y / th)
            # 区域掩膜（region 几何 → 降采样栅格）
            mask = None
            if region_polys is not None:
                mask = _rasterize_mask(region_polys, src.crs, new_transform, tw, th)
                if mask is None:
                    return None
            elif region_bbox is not None:
                from shapely.geometry import box

                mask = _rasterize_mask([box(*region_bbox)], src.crs, new_transform, tw, th)
                if mask is None:
                    return None
            data = src.read(
                band_inds, out_shape=(len(band_inds), th, tw),
                resampling=Resampling.average,
            ).astype("float32")
            nodata = src.nodata
            if nodata is not None:
                data = np.where(data == nodata, np.nan, data)
            finite = np.isfinite(data)
            region_ratio = (
                round(float(mask.sum()) / max(th * tw, 1), 4) if mask is not None else 1.0
            )
            band_stats = []
            for k, bindex in enumerate(band_inds):
                m = finite[k] if mask is None else (finite[k] & mask)
                vals = data[k][m]
                if vals.size == 0:
                    band_stats.append({"index": bindex, "valid_pixels": 0})
                    continue
                hist, edges = _hist(vals, bins=bins)
                band_stats.append({
                    "index": bindex,
                    "min": round(float(vals.min()), 6),
                    "max": round(float(vals.max()), 6),
                    "mean": round(float(vals.mean()), 6),
                    "std": round(float(vals.std()), 6),
                    "percentiles": _percentile_series(vals, percentiles),
                    "histogram": hist,
                    "edges": edges,
                    "valid_pixels": int(vals.size),
                })
            if not band_stats:
                return None
            return {
                "region": {
                    "kind": region_kind,
                    "note": region_note,
                    "polygon_count": len(region_polys) if region_polys is not None else 0,
                    "bbox_4326": [round(v, 6) for v in region_bbox] if region_bbox else None,
                    "region_ratio": region_ratio,
                },
                "bands": band_stats,
            }
    except Exception:  # noqa: BLE001
        logger.warning("calc_region_stats: %s 失败", src_path, exc_info=True)
        return None


# ---------------- 3) 光谱指数分布 ----------------
# 指数 → 所需波段角色（显式波段号覆盖优先，缺省走 get_spectral_bands 自动推断）
_INDEX_BAND_ROLES = {
    "NDVI": ("red", "nir"),
    "NDWI": ("green", "nir"),
    "MNDWI": ("green", "swir"),
    "EVI": ("red", "nir", "blue"),
}
_VALID_INDEX_TYPES = frozenset(_INDEX_BAND_ROLES)
_ROLE_TO_KEY = {"red": "red_band", "green": "green_band", "nir": "nir_band",
                "blue": "blue_band", "swir": "swir_band"}


def calc_flux_index(src_path: str, index_type: str = "NDVI", bbox_4326=None, *,
                    red_band=None, green_band=None, nir_band=None, blue_band=None,
                    swir_band=None, max_side: int = 768,
                    percentiles=DEFAULT_PERCENTILES, bins=_DEFAULT_BINS):
    """光谱指数分布统计（NDVI/NDWI/MNDWI/EVI），支持 bbox 内统计。

    显式波段号（*_band 参数）优先，缺省按 get_spectral_bands 自动推断；缺任一
    必要波段返回 None（工具侧降级 error，提示缺波段）。
    返回结构：
      {"index_type", "bands": {"red": n, ...使用的波段}, "bbox_4326": [...]|None,
       "mean","std","min","max","percentiles","histogram","edges",
       "valid_fraction", "valid_pixels"}
    """
    idx = str(index_type or "NDVI").strip().upper()
    if idx not in _VALID_INDEX_TYPES:
        return None
    overrides = {
        "red": red_band, "green": green_band, "nir": nir_band,
        "blue": blue_band, "swir": swir_band,
    }
    bbox = _valid_bounds(bbox_4326)
    # bbox 内统计：先 gdal 裁剪到临时文件（模块/波段无关，复用 clip_tif_to_bbox_4326）
    tmp_dir = None
    work_path = src_path
    try:
        if bbox:
            tmp_dir = tempfile.mkdtemp(prefix="flux_index_")
            crop_path = str(Path(tmp_dir) / "crop.tif")
            if not clip_tif_to_bbox_4326(src_path, crop_path, bbox):
                return None
            work_path = crop_path
        with rasterio.open(work_path) as src:
            x, y = src.width, src.height
            if not x or not y:
                return None
            try:
                auto = get_spectral_bands(src.count)
            except ValueError:
                auto = {}
            band_map = {}
            for role in _INDEX_BAND_ROLES[idx]:
                explicit = overrides[role]
                num = int(explicit) if explicit else auto.get(role)
                if not num or not (1 <= num <= src.count):
                    return None
                band_map[role] = num
            tw, th, x, y = _scale_len(x, y, max_side)
            inds = [band_map[r] for r in _INDEX_BAND_ROLES[idx]]
            data = src.read(
                inds, out_shape=(len(inds), th, tw),
                resampling=Resampling.average,
            ).astype("float32")
            nodata = src.nodata
            if nodata is not None:
                data = np.where(data == nodata, np.nan, data)
    finally:
        if tmp_dir:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    with np.errstate(divide="ignore", invalid="ignore"):
        if idx == "NDVI":
            index = (data[1] - data[0]) / (data[1] + data[0])      # (NIR-R)/(NIR+R)
        elif idx == "NDWI":
            index = (data[0] - data[1]) / (data[0] + data[1])      # (G-NIR)/(G+NIR)
        elif idx == "MNDWI":
            index = (data[0] - data[1]) / (data[0] + data[1])      # (G-SWIR)/(G+SWIR)
        else:  # EVI
            r, nir, b = data
            index = 2.5 * (nir - r) / (nir + 6.0 * r - 7.5 * b + 1.0)
    vals = index[np.isfinite(index) & np.isfinite(data).all(axis=0)]
    if vals.size == 0:
        return None
    hist, edges = _hist(vals, bins=bins)
    return {
        "index_type": idx,
        "bands": {r: band_map[r] for r in _INDEX_BAND_ROLES[idx]},
        "bbox_4326": [round(v, 6) for v in bbox] if bbox else None,
        "mean": round(float(vals.mean()), 6),
        "std": round(float(vals.std()), 6),
        "min": round(float(vals.min()), 6),
        "max": round(float(vals.max()), 6),
        "percentiles": _percentile_series(vals, percentiles),
        "histogram": hist,
        "edges": edges,
        "valid_fraction": round(float(vals.size) / max(vals.size + int(np.isnan(index).sum()), 1), 4),
        "valid_pixels": int(vals.size),
    }


__all__ = ["calc_quality", "calc_region_stats", "calc_flux_index",
           "DEFAULT_PERCENTILES"]