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


def render_thumbnail(src_path, max_dim=1200):
    """读取影像生成 JPEG 缩略图字节流（窗口化降采样 + 2%~98% 百分位拉伸，内存有界）。

    大图安全：rasterio 的 out_shape 降采样走分块读取/overview，不会整幅解码进内存。
    失败（无法打开/全无效值/编码错误）返回 None。
    """
    try:
        with rasterio.open(src_path) as src:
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
            return buf.getvalue()
    except Exception:
        return None


def render_overlay(src_path, bbox_4326, max_dim=2048):
    """渲染 JPEG 缩略图并在其上叠画 bbox 矩形（供 VLM bbox 修正的初始视图）。

    bbox 为 EPSG:4326，按 geotransform 映射到缩略图像素坐标叠画红框；
    让视觉模型在首图就能看到粗 bbox 位置。失败返回 None。
    """
    try:
        import numpy as np
        from PIL import Image, ImageDraw
        from rasterio.warp import transform as warp_transform

        with rasterio.open(src_path) as src:
            if src.crs is None:
                return None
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

            if bbox_4326 and len(bbox_4326) == 4:
                w, s, e, n = bbox_4326
                xs, ys = warp_transform("EPSG:4326", src.crs, [w, e, e, w], [s, s, n, n])
                inv = ~src.transform

                def _to_px(lon, lat):
                    col, row = inv * (float(lon), float(lat))
                    return col * scale, row * scale

                pts = [_to_px(lon, lat) for lon, lat in zip(xs, ys)]
                draw = ImageDraw.Draw(img)
                draw.line(pts + [pts[0]], fill=(255, 0, 0), width=max(2, round(max_dim / 200)))

            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=85, optimize=True)
            return buf.getvalue()
    except Exception:
        return None


def _render_base(src_path, max_dim):
    """渲染 JPEG 底图 PIL 图 + (scale, src.crs, src.transform)，供叠加层共用。

    内部复用 render_overlay 的降采样/百分位拉伸管线；失败返回 None。
    """
    try:
        import numpy as np

        with rasterio.open(src_path) as src:
            if src.crs is None:
                return None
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
            return img, scale, src.crs, src.transform
    except Exception:
        return None


def render_overlay_polygon(src_path, polygons_4326, max_dim=2048):
    """渲染 JPEG 缩略图并在其上叠画一个或多个 4326 多边形（半透明填充 + 描边）。

    供 VLM 矢量面精修的初始视图：让模型看到参照面（原面）所在位置，再判断漏加/多余。
    polygons_4326：shapely Polygon/MultiPolygon 或 GeoJSON 字典列表。
    失败返回 None。
    """
    try:
        from PIL import ImageDraw
        from rasterio.warp import transform as warp_transform

        base = _render_base(src_path, max_dim)
        if base is None:
            return None
        img, scale, src_crs, src_transform = base
        draw = ImageDraw.Draw(img, "RGBA")
        lw = max(2, round(max_dim / 200))

        for poly in polygons_4326 or []:
            # 兼容 shapely 与 GeoJSON dict
            coords = None
            if isinstance(poly, dict):
                try:
                    from shapely.geometry import shape as _shape
                    poly = _shape(poly)
                except Exception:  # noqa: BLE001
                    continue
            try:
                coords = list(poly.exterior.coords)
            except Exception:  # noqa: BLE001
                coords = None
            if not coords:
                continue
            xs = [c[0] for c in coords]
            ys = [c[1] for c in coords]
            gx, gy = warp_transform("EPSG:4326", src_crs, xs, ys)
            inv = ~src_transform
            pts = []
            for lon, lat in zip(gx, gy):
                col, row = inv * (float(lon), float(lat))
                pts.append((col * scale, row * scale))
            if len(pts) < 3:
                continue
            draw.polygon(pts, fill=(255, 0, 0, 40), outline=(255, 0, 0, 255), width=lw)

        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=85, optimize=True)
        return buf.getvalue()
    except Exception:
        return None
