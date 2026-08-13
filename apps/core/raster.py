import io

import numpy as np
import rasterio
from PIL import Image
from rasterio.enums import Resampling
from rasterio.warp import transform_bounds


def clip_tif_to_bbox_4326(src_path, out_path, bbox_4326):
    """把 TIF 按 4326 bbox 裁剪。bbox 先经 transform_bounds 变换到 TIF 自身 CRS，
    并与源范围求交集后作为 gdal.Warp 的 outputBounds（避免投影 TIF 下把经纬度当投影单位，
    也避免 transform_bounds 稠化重投影导致的外扩 nodata 边/丢边缘）。
    成功返回 out_path；bbox 缺失/越界/TIF 无 CRS/失败返回 None（调用方回退原图）。"""
    if not bbox_4326 or len(bbox_4326) != 4:
        return None
    w, s, e, n = bbox_4326
    if not (-180 <= w <= 180 and -180 <= e <= 180 and -90 <= s <= 90 and -90 <= n <= 90):
        return None
    from osgeo import gdal
    try:
        with rasterio.open(src_path) as src:
            if src.crs is None:
                return None
            left, bottom, right, top = transform_bounds("EPSG:4326", src.crs, w, s, e, n)
            src_left, src_bottom, src_right, src_top = src.bounds
            # 与源范围求交集，避免稠化重投影把 outputBounds 顶出源栅格
            left = max(left, src_left)
            bottom = max(bottom, src_bottom)
            right = min(right, src_right)
            top = min(top, src_top)
    except Exception:
        return None
    if left >= right or bottom >= top:
        return None
    try:
        if gdal.Warp(out_path, src_path, format="GTiff", outputBounds=(left, bottom, right, top)) is None:
            return None
    except Exception:
        return None
    return out_path


def tif_bounds_4326(tif_path):
    """返回 TIF 地理矩形范围在 EPSG:4326 下的 [minlon, minlat, maxlon, maxlat]，失败返回 None。"""
    try:
        with rasterio.open(tif_path) as src:
            if src.crs is None:
                return None
            left, bottom, right, top = src.bounds
            w, s, e, n = transform_bounds(src.crs, "EPSG:4326", left, bottom, right, top)
    except Exception:
        return None
    if w >= e or s >= n:
        return None
    return [w, s, e, n]


def tif_bounds_wkt_4326(tif_path):
    """返回 TIF 地理矩形范围在 EPSG:4326 下的 WKT POLYGON 字符串，供 PG ST_Intersects 过滤。"""
    b = tif_bounds_4326(tif_path)
    if not b:
        return None
    w, s, e, n = b
    return f"POLYGON(({w} {s},{e} {s},{e} {n},{w} {n},{w} {s}))"


def _render_rgb_jpeg(src, max_dim):
    """从已打开的 rasterio dataset 生成 JPEG 缩略图。

    窗口化降采样 + 2%~98% 百分位拉伸，内存有界（out_shape 走分块读取/overview，
    不会整幅解码进内存）。失败（全无效值/编码错误）返回 None。
    """
    x, y = src.width, src.height
    if not x or not y:
        return None
    scale = min(1.0, max_dim / max(x, y))
    tw = max(1, round(x * scale))
    th = max(1, round(y * scale))
    band_idx = (1, 2, 3)[: min(src.count, 3)]
    arr = src.read(
        band_idx,
        out_shape=(len(band_idx), th, tw),
        resampling=Resampling.average,
    )
    data = arr.astype("float32")
    if src.nodata is not None:
        data = np.where(data == src.nodata, np.nan, data)
    p2 = np.nanpercentile(data, 2)
    p98 = np.nanpercentile(data, 98)
    if not np.isfinite(p2) or not np.isfinite(p98) or p98 - p2 < 1e-9:
        return None
    data = np.clip((data - p2) / (p98 - p2), 0, 1)
    data = np.nan_to_num(data, nan=0.0)
    rgb = (data * 255).astype("uint8")
    if rgb.shape[0] < 3:
        rgb = np.repeat(rgb, 3 // rgb.shape[0] + 1, axis=0)[:3]
    rgb = np.transpose(rgb, (1, 2, 0))
    img = Image.fromarray(rgb, "RGB")
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=85, optimize=True)
    return buf.getvalue(), tw, th


def render_thumbnail(src_path, max_dim=1200):
    """读取影像生成 JPEG 缩略图字节流（窗口化降采样 + 2%~98% 百分位拉伸，内存有界）。

    大图安全：rasterio 的 out_shape 降采样走分块读取/overview，不会整幅解码进内存。
    失败（无法打开/全无效值/编码错误）返回 None。
    """
    try:
        with rasterio.open(src_path) as src:
            out = _render_rgb_jpeg(src, max_dim)
        return out[0] if out else None
    except Exception:
        return None


def render_thumbnail_with_meta(src_path_or_file, max_dim=2048):
    """读取影像（文件路径或可 seek 的二进制 file-like）生成 JPEG 缩略图，
    并返回实际缩略尺寸与 EPSG:4326 地理范围。

    返回 (jpeg_bytes, width, height, bounds)；bounds 为 [minlon, minlat, maxlon,
    maxlat]（影像无 CRS 时为 None）。失败返回 None。
    """
    try:
        with rasterio.open(src_path_or_file) as src:
            out = _render_rgb_jpeg(src, max_dim)
            if not out:
                return None
            jpeg, tw, th = out
            bounds = None
            if src.crs is not None:
                left, bottom, right, top = src.bounds
                w, s, e, n = transform_bounds(src.crs, "EPSG:4326", left, bottom, right, top)
                if w < e and s < n:
                    bounds = [w, s, e, n]
            return jpeg, tw, th, bounds
    except Exception:
        return None
