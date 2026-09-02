import io

import numpy as np
import rasterio
from PIL import Image
from rasterio.enums import ColorInterp, Resampling
from rasterio.warp import transform_bounds

from .spectral import get_spectral_bands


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
    """返回 TIF 地理矩形范围在 EPSG:4326 下的 [minlon, minlat, maxlon, maxlat]，失败返回 None。

    __geographic 影像（WGS84 等，bounds 本就是经纬度）直接返回，不做 EPSG:4326 重投影——
    规避本机 PROJ 数据库被 PostgreSQL 自带 proj.db 污染（布局版本不兼容）时
    CRS.from_epsg('EPSG:4326') 查找失败、transform_bounds 抛异常 → bounds 恒 None 的坑。
    """
    try:
        with rasterio.open(tif_path) as src:
            if src.crs is None:
                return None
            left, bottom, right, top = src.bounds
            if src.crs.is_geographic:
                # 已经是地理经纬度（单位 degree）：返回源范围即近似 4326，跳过重投影
                w, s, e, n = left, bottom, right, top
            else:
                try:
                    w, s, e, n = transform_bounds(src.crs, "EPSG:4326", left, bottom, right, top)
                except Exception:  # noqa: BLE001
                    # PROJ 数据库缺失/损坏无法重投影：若源为地理影像仍直接返回近似范围，
                    # 宁可给近似 bounds 叠加，也不让上传预览/结果叠加因 bounds=None 整体不可用
                    return None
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


def _pick_rgb_band_idx(src):
    """按 R,G,B 顺序返回要渲染的 1-based 波段号元组。

    - 影像前 3 波段标注为 R,G,B（普通照片/RGB TIF）→ 保持 1,2,3 原序
    - 多光谱影像按传感器映射取真彩色波段（S2/Landsat: 4,3,2；GF: 3,2,1），
      避免把 B1/B2/B3（蓝系波段）当作 RGB 导致整图偏蓝
    - 波段数不足 3 或未知 → 回退 (1,2,3)[:count]，由调用方灰度复制
    """
    count = src.count
    if count < 3:
        return tuple(range(1, count + 1))
    try:
        if tuple(src.colorinterp[:3]) == (ColorInterp.red, ColorInterp.green, ColorInterp.blue):
            return (1, 2, 3)
    except Exception:  # noqa: BLE001
        pass
    try:
        bands = get_spectral_bands(count)
    except ValueError:
        return (1, 2, 3)
    idx = (bands.get("red"), bands.get("green"), bands.get("blue"))
    if all(idx):
        return tuple(idx)
    return (1, 2, 3)


def _percentile_stretch(data, nodata):
    """逐波段 2%~98% 百分位拉伸为 0~1 float32；全无效/零动态返回 None。

    逐波段独立拉伸保留各波段相对动态，避免跨波段合并拉伸压扁色差导致偏色。
    """
    if nodata is not None:
        data = np.where(data == nodata, np.nan, data)
    data = data.astype("float32")
    p2 = np.nanpercentile(data, 2, axis=(1, 2), keepdims=True)
    p98 = np.nanpercentile(data, 98, axis=(1, 2), keepdims=True)
    if (
        not np.isfinite(p2).all()
        or not np.isfinite(p98).all()
        or ((p98 - p2) < 1e-9).any()
    ):
        return None
    data = np.clip((data - p2) / (p98 - p2), 0, 1)
    return np.nan_to_num(data, nan=0.0)


def _render_rgb_jpeg(src, max_dim):
    """从已打开的 rasterio dataset 生成 JPEG 缩略图。

    窗口化降采样 + 逐波段 2%~98% 百分位拉伸，内存有界（out_shape 走分块读取/overview，
    不会整幅解码进内存）。失败（全无效值/编码错误）返回 None。
    """
    x, y = src.width, src.height
    if not x or not y:
        return None
    scale = min(1.0, max_dim / max(x, y))
    tw = max(1, round(x * scale))
    th = max(1, round(y * scale))
    band_idx = _pick_rgb_band_idx(src)
    arr = src.read(
        band_idx,
        out_shape=(len(band_idx), th, tw),
        resampling=Resampling.average,
    )
    data = _percentile_stretch(arr, src.nodata)
    if data is None:
        return None
    rgb = (data * 255).astype("uint8")
    if rgb.shape[0] < 3:
        rgb = np.repeat(rgb, 3 // rgb.shape[0] + 1, axis=0)[:3]
    rgb = np.transpose(rgb, (1, 2, 0))
    img = Image.fromarray(rgb, "RGB")
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=85, optimize=True)
    return buf.getvalue(), tw, th


def render_thumbnail(src_path, max_dim=1200):
    """读取影像生成 JPEG 缩略图字节流（窗口化降采样 + 逐波段 2%~98% 百分位拉伸，内存有界）。

    大图安全：rasterio 的 out_shape 降采样走分块读取/overview，不会整幅解码进内存。
    失败（无法打开/全无效值/编码错误）返回 None。
    """
    try:
        with rasterio.open(src_path) as src:
            out = _render_rgb_jpeg(src, max_dim)
        return out[0] if out else None
    except Exception:
        return None


def _render_base(src_path, max_dim):
    """渲染 JPEG 底图 PIL 图 + (scale, src.crs, src.transform)，供叠加层共用。

    内部实现降采样/百分位拉伸渲染管线；失败返回 None。
    """
    try:
        with rasterio.open(src_path) as src:
            if src.crs is None:
                return None
            x, y = src.width, src.height
            if not x or not y:
                return None
            scale = min(1.0, max_dim / max(x, y))
            tw = max(1, round(x * scale))
            th = max(1, round(y * scale))
            band_idx = _pick_rgb_band_idx(src)
            arr = src.read(
                band_idx,
                out_shape=(len(band_idx), th, tw),
                resampling=Resampling.average,
            )
            data = _percentile_stretch(arr, src.nodata)
            if data is None:
                return None
            rgb = (data * 255).astype("uint8")
            if rgb.shape[0] < 3:
                rgb = np.repeat(rgb, 3 // rgb.shape[0] + 1, axis=0)[:3]
            rgb = np.transpose(rgb, (1, 2, 0))
            img = Image.fromarray(rgb, "RGB")
            return img, scale, src.crs, src.transform
    except Exception:
        return None


def _overlay_project_coords(coords, src_crs, src_transform, scale):
    """把一组 (lon, lat) 坐标投影到渲染图像素坐标列表；失败返回 None。"""
    from rasterio.warp import transform as warp_transform

    xs = [c[0] for c in coords]
    ys = [c[1] for c in coords]
    gx, gy = warp_transform("EPSG:4326", src_crs, xs, ys)
    inv = ~src_transform
    pts = []
    for lon, lat in zip(gx, gy):
        col, row = inv * (float(lon), float(lat))
        pts.append((col * scale, row * scale))
    return pts


def overlay_drawable_count(polygons_4326):
    """统计可叠加渲染的几何个数（Polygon 需 exterior、Line 需 coords）；失败计 0。

    供审核工具在调 VLM 前校验「叠加是否真的画了东西」：线要素结果
    （如 clip_connectfunc 的 MultiLineString 河段）在旧版只支持面的渲染里会被
    全部静默跳过 → VLM 拿到裸影像幻觉出「合并/遗漏」等不存在的问题（518 案例）。
    """
    n = 0
    for poly in polygons_4326 or []:
        try:
            geom = poly
            if isinstance(geom, dict):
                from shapely.geometry import shape as _shape
                geom = _shape(geom)
            gt = getattr(geom, "geom_type", "") or ""
            if gt in ("LineString", "MultiLineString"):
                if geom.coords or list(getattr(geom, "geoms", []) or []):
                    n += 1
            elif getattr(geom, "exterior", None) is not None:
                n += 1
        except Exception:  # noqa: BLE001 —— 单个几何异常不计入
            continue
    return n


def render_overlay_polygon(src_path, polygons_4326, max_dim=2048):
    """渲染 JPEG 缩略图并在其上叠画一个或多个 4326 几何（失败返回 None）。

    供 VLM 矢量面精修的初始视图与审核叠加渲染：让模型看到参照面（原面）所在位置，
    再判断漏加/多余。polygons_4326：shapely Polygon/MultiPolygon/LineString/
    MultiLineString 或 GeoJSON 字典列表——**面**画半透明填充 + 描边，**线**
    （如河流连通段的线结果）画不透明粗线，二者都保证在叠加图上清晰可见。
    """
    try:
        from PIL import ImageDraw

        base = _render_base(src_path, max_dim)
        if base is None:
            return None
        img, scale, src_crs, src_transform = base
        draw = ImageDraw.Draw(img, "RGBA")
        lw = max(2, round(max_dim / 200))

        for poly in polygons_4326 or []:
            # 兼容 shapely 与 GeoJSON dict
            geom = poly
            if isinstance(geom, dict):
                try:
                    from shapely.geometry import shape as _shape
                    geom = _shape(geom)
                except Exception:  # noqa: BLE001
                    continue
            gt = getattr(geom, "geom_type", "") or ""
            if gt in ("LineString", "MultiLineString"):
                # 线几何（河流中心线/连通段等）：粗实线叠加，保证小尺度下可见
                lines = [geom] if gt == "LineString" else list(getattr(geom, "geoms", []) or [])
                for line in lines:
                    coords = list(getattr(line, "coords", []) or [])
                    if len(coords) < 2:
                        continue
                    pts = _overlay_project_coords(coords, src_crs, src_transform, scale)
                    if pts:
                        draw.line(pts, fill=(255, 0, 0, 255), width=lw, joint="curve")
                continue
            # 面几何：半透明填充 + 描边
            coords = None
            try:
                coords = list(geom.exterior.coords)
            except Exception:  # noqa: BLE001
                coords = None
            if not coords:
                continue
            pts = _overlay_project_coords(coords, src_crs, src_transform, scale)
            if not pts or len(pts) < 3:
                continue
            draw.polygon(pts, fill=(255, 0, 0, 40), outline=(255, 0, 0, 255), width=lw)

        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=85, optimize=True)
        return buf.getvalue()
    except Exception:
        return None


def render_overlay_crop(src_path, bbox_4326, polygons_4326=None, max_dim=768):
    """按 bbox 裁剪 TIF 后渲染影像+可选多边形叠加局部图，返回 JPEG 字节（失败 None）。

    供 visualize_polygon 在任意局部区域做**放大视图**：VLM 在全图降采样里看不见的
    小支流/边界细节，经裁剪后在此以接近全分辨率渲染出来（bbox 越小分辨率越高），
    配合叠加面（红面）让模型看清「当前面是否贴合 / 是否误包山坡」。
    polygons_4326：shapely 多边形或 GeoJSON 列表（本机维护，不进模型上下文）。
    使用临时文件裁剪后渲染，函数结束自动清理。
    """
    import os
    import tempfile

    try:
        with tempfile.TemporaryDirectory(prefix="overlay_crop_") as td:
            crop = os.path.join(td, "crop.tif")
            if not clip_tif_to_bbox_4326(str(src_path), crop, bbox_4326):
                return None
            return render_overlay_polygon(crop, polygons_4326, max_dim=max_dim)
    except Exception:
        return None


def render_index_overlay(src_path, bbox_4326, index, polygons_4326=None, max_dim=768):
    """按 bbox 裁剪后渲染**光谱指数切片**（NDVI/NDWI/MNDWI 灰阶）+ 可选多边形叠加。

    供 visualize_polygon(index=...) 让 VLM 直接「看」水体/植被信号——RGB 里难以分辨
    的细弱水体（河谷阴影、泥沙水色）在 MNDWI/NDWI 灰阶上对比鲜明，止住「勾到别处」。
    index：ndvi / ndwi / mndwi（MNDWI 缺 SWIR 自动回退 NDWI，与 featuremask 一致）；
    polygons_4326：shapely 多边形或 GeoJSON 列表（本机维护，不进模型上下文）。
    逻辑：裁剪 → 波段算指数 → 2%~98% 百分位拉伸 → 经临时 RGB TIF 复用 render_overlay_polygon
    的投影叠加绘制（同一套像素→经纬度变换）。失败返回 None。
    """
    import os
    import tempfile

    try:
        with tempfile.TemporaryDirectory(prefix="idx_overlay_") as td:
            crop = os.path.join(td, "crop.tif")
            if not clip_tif_to_bbox_4326(str(src_path), crop, bbox_4326):
                return None
            with rasterio.open(crop) as ds:
                bands = get_spectral_bands(ds.count)
                if index not in ("ndvi", "ndwi", "mndwi"):
                    return None
                if index == "mndwi":
                    # MNDWI 缺 SWIR → 回退 NDWI（同 featuremask._pick_index）
                    if bands.get("swir") is None:
                        index = "ndwi"
                if index == "ndvi":
                    need = (bands.get("red"), bands.get("nir"))
                else:  # ndwi / mndwi
                    second = bands.get("swir") if index == "mndwi" else bands.get("nir")
                    need = (bands.get("green"), second)
                if any(b is None for b in need):
                    return None
                a0, a1 = ds.read(list(need)).astype("float32")
                nodata = ds.nodata
                transform = ds.transform
                crs = ds.crs
            if nodata is not None:
                a0 = np.where(a0 == nodata, np.nan, a0)
                a1 = np.where(a1 == nodata, np.nan, a1)
            with np.errstate(divide="ignore", invalid="ignore"):
                if index == "ndvi":
                    idx = (a1 - a0) / (a1 + a0)  # (NIR-R)/(NIR+R)
                else:
                    idx = (a0 - a1) / (a0 + a1)  # (G-SWIR/NIR)/(G+SWIR/NIR)
            valid = idx[np.isfinite(idx)]
            if valid.size == 0:
                return None
            p2, p98 = np.percentile(valid, [2, 98])
            if not (np.isfinite(p98 - p2)) or p98 - p2 < 1e-9:
                return None
            stretched = np.clip((idx - p2) / (p98 - p2), 0, 1)
            u8 = np.nan_to_num(stretched, nan=0.0)
            u8 = (u8 * 255).astype("uint8")
            rgb = np.stack([u8, u8, u8], axis=0)  # 灰阶复制为 RGB（与 RGB 渲染同通道）
            idx_rgb = os.path.join(td, "index_rgb.tif")
            with rasterio.open(
                idx_rgb, "w", driver="GTiff", height=u8.shape[0], width=u8.shape[1],
                count=3, dtype="uint8", transform=transform, crs=crs,
            ) as wdst:
                wdst.write(rgb)
            return render_overlay_polygon(idx_rgb, polygons_4326, max_dim=max_dim)
    except Exception:
        return None
