"""按模块目标特征的本机像素测量（VLM bbox 修正 Agent 的可选复核工具 / v2 特征掩膜数据源）。

模块 → 光谱指数：
- 水体类（water_auto / black_water / est_ph / leg_ena / leg_tsm / sea_ea / clip_connectfunc）→ NDWI
  （clip_connectfunc 水资源过度开发=河流连通性，目标特征为水体，纳入 NDWI）；water class 可显式
  用 MNDWI（G-SWIR，抑制泥沙/浅水反射，比 NDWI 更贴合清水），缺 SWIR 波段自动回退 NDWI
- 植被类（forest_land_optics / vgt_des）→ NDVI
- 其余模块无明确光谱特征 → `{degraded: True}`（由 VLM 视觉兜底）

流水线：bbox 裁剪 → 指数掩膜（缺省 Otsu + 形态学；传入 index_threshold 时改用**显式阈值**
`idx > index_threshold`，是 VLM 收紧/放松边界、根治「Otsu 一刀切导致范围过大」的精度扳手）
→ grabCut 边缘吸附（best-effort）→ 最大连通域（剔噪声）→ 矢量化 → 4326 外接框/占比/置信。

范围过大启发：feature_fraction 超过类对应上限 → 回灌 `suspicious=True`（如水体 >0.5 疑似河谷/
阴影），VLM 据此 decide 该面是否要收紧/删除，无需盲看几何。

全在本机原生分辨率完成，原始 TIF 不外发（红线#3 仅渲染图出本机）。
"""
import logging
import shutil
import tempfile
from pathlib import Path

import cv2
import numpy as np
import rasterio
from django.conf import settings
from rasterio.warp import transform_geom

from .raster import clip_tif_to_bbox_4326
from .spectral import get_spectral_bands

logger = logging.getLogger(__name__)

_NDWI_MODULES = {"water_auto", "black_water", "est_ph", "leg_ena", "leg_tsm", "sea_ea",
                 "clip_connectfunc"}  # 水资源过度开发=河流连通性，目标特征为水体 → NDWI
_NDVI_MODULES = {"forest_land_optics", "vgt_des"}
_INDEX_LABEL = {"ndwi": "水体", "mndwi": "水体", "ndvi": "植被"}
# 显式 class_type → 首选指数（water 用 MNDWI 抑制泥沙/浅水反射，缺 SWIR 自动回退 NDWI，见 _pick_index）
_CLASS_INDEX = {"water": "mndwi", "crop": "ndvi", "forest": "ndvi"}
# 范围过大启发：特征占比超过此上限即判 suspicious（水体 >0.5 高度疑似河谷/阴影/背光）
_SUSPICIOUS_FRAC = {"ndwi": 0.5, "mndwi": 0.5, "ndvi": 0.8}


def feature_index(module: str):
    """模块 → 光谱指数名（ndwi / ndvi），无对应指数返回 None。"""
    if module in _NDWI_MODULES:
        return "ndwi"
    if module in _NDVI_MODULES:
        return "ndvi"
    return None


def feature_class(module: str):
    """模块 → 目标表征类（water / vegetation），供提示词与 class_type 判定；无则 None。"""
    if module in _NDWI_MODULES:
        return "water"
    if module in _NDVI_MODULES:
        return "vegetation"
    return None


def _pick_index(tif_path, module, class_type=None, requested=None):
    """解析最终光谱指数名。优先级：requested > class_type > module；water 显式 MNDWI 时
    无 SWIR 波段自动回退 NDWI；无任何命中返回 None（调用方降级视觉兜底）。绝不抛异常。"""
    try:
        idx = requested or _CLASS_INDEX.get(
            class_type or feature_class(module), feature_index(module)
        )
        if idx == "mndwi":
            try:
                with rasterio.open(str(tif_path)) as ds:
                    bands = get_spectral_bands(ds.count)
                if bands.get("swir") is None:
                    return "ndwi"  # 无 SWIR（GF 3/4 波段）→ 回退 NDWI
            except Exception:
                return "ndwi"
        return idx
    except Exception:
        return None


def measure_feature_regions(tif_path, bbox_4326, module, *, max_side=4096,
                            max_features=8, min_area_frac=None, index=None,
                            index_threshold=None, class_type=None, adaptive=True):
    """在 bbox 内返回前 N 个目标特征连通域各自独立的 4326 精确多边形（绝不抛异常）。

    复用 measure_feature_region 的 裁剪→指数掩膜 管线，但按面积取前 N 个连通域
    （而非只取最大域）逐个矢量化，供场景级批量提案（scan_features）使用：
    CV 提案多个候选精确面、VLM 甄别增删，避免从零勾画时一个 bbox 一个 bbox 地猜。

    index/index_threshold/class_type 语义同 measure_feature_region（阈值收紧扳手，
    water 可显式 mndwi，缺 SWIR 自动回退 NDWI）。

    max_side 默认 4096（scan 保近原生分辨率，窄河不被降采样溶解；单面 measure 仍 2048）；
    adaptive=True 走 `_adaptive_scan_mask`（窄水体/细支流的分块局部阈值 + 闭运算桥接，宁多勿漏，
    代价是候选变多、靠下游 suspicious + VLM visualize 核验兜底）。

    返回 [{"polygon_geojson", "bbox_4326", "area_deg2", "centroid",
            "fraction", "confidence", "suspicious"}...]；无对应指数/无目标/失败返回 []。
    """
    try:
        index = _pick_index(tif_path, module, class_type, index)
        if index is None:
            return []
        tmp = Path(tempfile.mkdtemp(prefix="bbox_scan_"))
        try:
            idx, transform, nodata, tw, th, rgb, src_crs = _compute_index(
                tif_path, bbox_4326, index, max_side, tmp
            )
            mask = (
                _adaptive_scan_mask(idx, nodata, tw, th, index_threshold=index_threshold)
                if adaptive
                else _index_mask(idx, nodata, tw, th, index_threshold=index_threshold)
            )
            # **有意跳过 grabCut**：grabCut 内部 k-means 初始化带随机性，best-effort 下可能
            # 非确定地合并/擦除连通域——对「CV 批量提案多个候选面、VLM 甄别」的场景是灾难
            # （候选数漂移）。批扫描用纯指数掩膜（Otsu/显式阈值+形态学，已确定性剔噪声）的连通域，
            # 边界贴合度仍远优于包围盒矩形；单面 measure_feature_region 保留 grabCut 吸边缘。
            num, labels, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
            if num <= 1:
                return []
            areas = stats[1:, cv2.CC_STAT_AREA]  # label 1..num-1 的像素面积
            order = list(range(1, num))
            order.sort(key=lambda i: areas[i - 1], reverse=True)
            mask_total = int(mask.sum()) or 1
            total_px = max(tw * th, 1)

            from shapely.geometry import shape

            out = []
            for comp_id in order[: max_features]:
                comp_mask = np.where(labels == comp_id, 1, 0).astype("uint8")
                geom = _component_geojson(comp_mask, transform, src_crs)
                if geom is None:
                    continue
                poly = shape(geom)
                area = poly.area
                if not np.isfinite(area) or area <= 0:
                    continue
                frac = round(min(1.0, areas[comp_id - 1] / total_px), 4)
                if min_area_frac and frac < min_area_frac:
                    continue
                w, s, e, n = poly.bounds
                suspicious, susp_reason = _suspicious(index, frac)
                out.append({
                    "polygon_geojson": geom,
                    "bbox_4326": [round(v, 6) for v in (w, s, e, n)],
                    "area_deg2": round(area, 10),
                    "centroid": [round(v, 6) for v in poly.centroid.coords[0]],
                    "fraction": frac,
                    "confidence": round(min(1.0, areas[comp_id - 1] / mask_total), 2),
                    "suspicious": suspicious,
                    "suspicious_reason": susp_reason,
                })
            return out
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    except Exception as exc:  # noqa: BLE001 —— 批量测量容错，绝不向上抛
        logger.warning("measure_feature_regions 失败: %s", exc, exc_info=True)
        return []


def measure_feature_region(tif_path, bbox_4326, module, *, max_side=2048,
                           index=None, index_threshold=None, class_type=None):
    """在 bbox 内测量目标特征的像素范围，返回结构化 dict（绝不抛异常）。

    ok=False / degraded=True 表示无法测量（无对应指数 / 缺波段 / 裁剪失败），
    由上层（bbox Agent）退回 VLM 视觉框。

    index：显式指定光谱指数名（ndwi/mndwi/ndvi），覆盖模块默认映射；
    index_threshold：显式二值阈值（原始指数尺度，如 mndwi>0.4），替代 Otsu——
        是 VLM 收紧/放松边界的精度扳手（范围过大→提高阈值收进；漏标→降低放宽）；
    class_type：目标类（water/crop/forest），映射默认指数（water 显式 mndwi 自动回退。
    """
    try:
        index = _pick_index(tif_path, module, class_type, index)
        if index is None:
            return _degraded(f"模块 {module} 无对应光谱指数，仅可视觉兜底")
        tmp = Path(tempfile.mkdtemp(prefix="bbox_refine_"))
        try:
            idx, transform, nodata, tw, th, rgb, src_crs = _compute_index(
                tif_path, bbox_4326, index, max_side, tmp
            )
            mask = _index_mask(idx, nodata, tw, th, index_threshold=index_threshold)
            mask = _grabcut_refine(rgb, mask)
            comp, largest_area, num_comps = _largest_component(mask)
            if comp is None:
                return _degraded("未检测到目标特征像素")
            geojson = _feature_geojson(comp, transform, src_crs)
            if geojson is None:
                return _degraded("目标特征矢量化失败")
            from shapely.geometry import shape

            poly = shape(geojson)
            w, s, e, n = poly.bounds
            total = tw * th
            fraction = round(min(1.0, largest_area / max(total, 1)), 4)
            mask_total = int(mask.sum())
            confidence = round(min(1.0, largest_area / max(mask_total, 1)), 2)
            suspicious, susp_reason = _suspicious(index, fraction)
            return {
                "ok": True,
                "degraded": False,
                "index": index,
                "index_threshold": index_threshold,
                "class_type": class_type,
                "feature": _INDEX_LABEL[index],
                "feature_bbox_4326": [round(v, 6) for v in (w, s, e, n)],
                "polygon_geojson": geojson,
                "feature_fraction": fraction,
                "confidence": confidence,
                "suspicious": suspicious,
                "suspicious_reason": susp_reason,
                "stats": {"pixels": total, "largest_area": int(largest_area), "components": num_comps},
            }
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    except Exception as exc:  # noqa: BLE001 —— 测量工具容错，绝不向上抛
        logger.warning("measure_feature_region 失败: %s", exc, exc_info=True)
        return _degraded(f"测量失败：{exc}")


def _degraded(reason: str) -> dict:
    return {"ok": False, "degraded": True, "reason": reason}


def _suspicious(index, fraction):
    """范围过大启发：特征占比超类上限 → (True, reason)；否则 (False, "")。"""
    cap = _SUSPICIOUS_FRAC.get(index, 0.6)
    if fraction is not None and fraction >= cap:
        return True, (
            f"该特征占比 {fraction:.2f} 超过 {cap}，疑似范围过大（混入河谷/阴影/背光/背景）。"
            "请用 visualize_polygon 复核；确为误检用 delete_vector 删除，边界过度膨胀用 "
            "modify_vector 传入更高 index_threshold 收紧。"
        )
    return False, ""


def _compute_index(tif_path, bbox_4326, index, max_side, tmp: Path):
    """裁剪 + 计算指数，返回 (index_2d, transform, nodata, tw, th, rgb, src_crs)。"""
    from rasterio.enums import Resampling
    from rasterio.transform import Affine

    crop_path = tmp / "crop.tif"
    if not clip_tif_to_bbox_4326(str(tif_path), str(crop_path), bbox_4326):
        raise ValueError("bbox 裁剪失败或越界")
    with rasterio.open(crop_path) as ds:
        count = ds.count
        bands = get_spectral_bands(count)  # 波段数不支持时抛 ValueError
        if index == "mndwi":
            need = [bands["green"], bands["swir"]]
        elif index == "ndwi":
            need = [bands["green"], bands["nir"]]
        else:  # ndvi
            need = [bands["red"], bands["nir"]]
        if any(b is None for b in need):
            raise ValueError("缺少所需波段（无近红外/SWIR 等）")
        src_crs = ds.crs
        w, h = ds.width, ds.height
        scale = min(1.0, max_side / max(w, h))
        tw = max(1, round(w * scale))
        th = max(1, round(h * scale))
        nodata = ds.nodata
        # 指数读数用 nearest 而非 average：窄河/细支流在平均重采样中会和两岸混合像元交融、
        # 指数被稀释到阈值下被抹掉；nearest 最多产生锯齿但**保留特征存在性**，是「细流溶解」的解药。
        idx_arr = ds.read(need, out_shape=(len(need), th, tw), resampling=Resampling.nearest).astype("float32")
        rgb_arr = ds.read(
            (1, 2, 3)[: min(count, 3)],
            out_shape=(min(count, 3), th, tw),
            resampling=Resampling.average,
        )
        sx, sy = w / tw, h / th
        new_transform = ds.transform * Affine.scale(sx, sy)

    if nodata is not None:
        idx_arr = np.where(idx_arr == nodata, np.nan, idx_arr)
        rgb_arr = np.where(rgb_arr == nodata, 0, rgb_arr)
    b0, b1 = idx_arr
    with np.errstate(divide="ignore", invalid="ignore"):
        if index == "mndwi":
            idx = (b0 - b1) / (b0 + b1)  # (G - SWIR) / (G + SWIR)
        elif index == "ndwi":
            idx = (b0 - b1) / (b0 + b1)  # (G - NIR) / (G + NIR)
        else:
            idx = (b1 - b0) / (b1 + b0)  # (NIR - R) / (NIR + R)

    rgb = _to_rgb_uint8(rgb_arr)
    return idx, new_transform, nodata, tw, th, rgb, src_crs


def _to_rgb_uint8(rgb_arr):
    """多波段数组（C,H,W）→ HxWx3 uint8，做百分位拉伸。"""
    data = rgb_arr.astype("float32")
    p2 = np.nanpercentile(data, 2)
    p98 = np.nanpercentile(data, 98)
    if not np.isfinite(p2) or not np.isfinite(p98) or p98 - p2 < 1e-9:
        data = np.clip(data, 0, 255) / 255.0
    else:
        data = np.clip((data - p2) / (p98 - p2), 0, 1)
    rgb = np.nan_to_num(data, nan=0.0)
    rgb = (rgb * 255).astype("uint8")
    if rgb.shape[0] < 3:
        rgb = np.repeat(rgb, 3 // rgb.shape[0] + 1, axis=0)[:3]
    return np.transpose(rgb, (1, 2, 0))


def _proportional_k(tw, th, divisor=200, cap=None):
    """按场景边长推算的形态学内核尺寸（保证奇数）：edge/divisor*2+1，可按 cap 封顶。"""
    k = max(3, round(min(tw, th) / divisor) * 2 + 1)
    return k if cap is None else min(k, cap)


def _index_mask(idx, nodata, tw, th, index_threshold=None, open_k=None, close_k=None):
    """指数 → 二值目标特征掩膜（缺省 Otsu；显式 index_threshold 时用原始指数阈值）。

    index_threshold 语义为**原始指数尺度**（如 MNDWI>0.4）：NODATA 置 -inf 保证不进掩膜，
    是 VLM 收紧/放松边界、根治「一刀切范围过大」的扳手。

    open_k/close_k 形态学内核解耦：**开运算固定小核（去孤立噪点，不抹细特征）**，闭运算默认
    比例核（桥接近处断流）。曾因 open 用与场景边长成正比的大核（满幅 2048 → 核≈21px）把
    河宽仅数像素的细支流整段抹掉——开运算是「断流漏标」的第一物理凶手，故剥离开运算的清燥
    职责（小核）与闭运算的连接职责（比例核）。
    """
    finite = np.isfinite(idx)
    if index_threshold is None:
        valid = idx[finite]
        if valid.size == 0:
            raise ValueError("无有效像素")
        p2, p98 = np.percentile(valid, [2, 98])
        if not np.isfinite(p98 - p2) or p98 - p2 < 1e-9:
            raise ValueError("指数动态范围过小")
        ui = np.clip((idx - p2) / (p98 - p2), 0, 1)
        ui8 = (ui * 255).astype("uint8")
        ui8[~finite] = 0
        _, otsu = cv2.threshold(ui8, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
        mask = (otsu > 0).astype("uint8")  # 高指数 = 目标特征（水/植被）
    else:
        raw = np.where(finite, idx, -np.inf)
        mask = (raw > index_threshold).astype("uint8")
        mask[~finite] = 0
    ko = max(3, open_k or 3)  # 开运算固定小核：只清孤立噪点，不抹细长特征
    kc = _proportional_k(tw, th, divisor=200) if close_k is None else max(3, close_k)
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (ko, ko)))
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (kc, kc)))
    return mask


def _adaptive_scan_mask(idx, nodata, tw, th, index_threshold=None):
    """窄水体/细支流自适应掩膜（scan 专供）：在 Otsu/显式高锚之外，分块局部放宽阈值。

    单阈值 T 只能切主水体；细长、弯曲、可能断开的小水体其 MNDWI 因混合像元/浅水/湍流而
    低于 T 被场级漏掉。做法（等价于「局部直方图均衡 + 局部低阈值 + 闭运算桥接」）：
    1) 高锚 = 常规掩膜（Otsu 或显式 index_threshold，开运算小核）；
    2) 把场景分成 block；**可扩展块 = 自身或 8 邻域含高锚水体**——细流常与主水体相连或在邻块，
       孤块（远离任何水体）不扩展，防纯陆地误报爆炸。对可扩展块纳入其高于「块自身低阈值」
       的弱水像素（局部阈值 = 块第 12 分位；显式 index_threshold 时以 0.6 倍为全局下限，0.2→0.12）；
    3) 中等闭运算把断流像素桥接成连续河道。

    代价：候选会变多、可能带上弱边界，靠下游 suspicious 启发 + VLM visualize 核验兜底
    （宁多勿漏）。
    """
    high = _index_mask(idx, nodata, tw, th, index_threshold=index_threshold, open_k=3, close_k=3)
    finite = np.isfinite(idx)
    valid = idx[finite]
    if valid.size == 0:
        return high
    if index_threshold is not None:
        glob_low = max(index_threshold * 0.6, -1.0)
    else:
        glob_low = float(np.percentile(valid, 10))
    raw = np.where(finite, idx, -np.inf)
    bw = max(64, round(min(tw, th) / 8))
    # 块栅格种子标记：含高锚水体的块 = 1
    nb_y = max(1, (th + bw - 1) // bw)
    nb_x = max(1, (tw + bw - 1) // bw)
    seed_blk = np.zeros((nb_y, nb_x), dtype=bool)
    for by in range(nb_y):
        for bx in range(nb_x):
            if high[by*bw:(by+1)*bw, bx*bw:(bx+1)*bw].sum() > 0:
                seed_blk[by, bx] = True
    # 可扩展 = 自身或 8 邻域有种子（细流可能单独占一块，与主水相邻接）
    eligible = cv2.dilate(
        seed_blk.astype("uint8"),
        cv2.getStructuringElement(cv2.MORPH_RECT, (3, 3)),
    ).astype(bool)
    out = high.copy()
    for by in range(nb_y):
        for bx in range(nb_x):
            if not eligible[by, bx]:
                continue
            y0, y1 = by*bw, min(by*bw + bw, th)
            x0, x1 = bx*bw, min(bx*bw + bw, tw)
            blk_finite = finite[y0:y1, x0:x1]
            blk_valid = idx[y0:y1, x0:x1][blk_finite]
            if blk_valid.size == 0:
                continue
            b_low = max(glob_low, float(np.percentile(blk_valid, 12)))
            out[y0:y1, x0:x1] |= (raw[y0:y1, x0:x1] > b_low).astype("uint8")
    kc = min(_proportional_k(tw, th, divisor=300), 15)
    out = cv2.morphologyEx(out, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (kc, kc)))
    return out


def _grabcut_refine(rgb, mask):
    """grabCut 把掩膜边界吸附到真实特征边缘；失败回退原始掩膜。"""
    if rgb is None or rgb.shape[0] < 2 or rgb.shape[1] < 2:
        return mask
    gm = np.full(mask.shape, cv2.GC_PR_BGD, dtype="uint8")
    gm[mask > 0] = cv2.GC_FGD
    # 图像四边缘（必然背景）标为确定背景，帮助区分前景/背景
    gm[:, :1] = cv2.GC_BGD
    gm[:, -1:] = cv2.GC_BGD
    gm[:1, :] = cv2.GC_BGD
    gm[-1:, :] = cv2.GC_BGD
    bgd_model = np.zeros((1, 65), np.float64)
    fgd_model = np.zeros((1, 65), np.float64)
    try:
        cv2.grabCut(rgb, gm, None, bgd_model, fgd_model, 5, cv2.GC_INIT_WITH_MASK)
    except cv2.error:
        return mask
    return np.where((gm == cv2.GC_FGD) | (gm == cv2.GC_PR_FGD), 1, 0).astype("uint8")


def _largest_component(mask):
    """最大连通域（目标特征主体，剔噪声斑块），返回 (comp_mask, area, n_components)。"""
    num, labels, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
    if num <= 1:
        return None, 0, num - 1
    areas = stats[1:, cv2.CC_STAT_AREA]
    idx = int(np.argmax(areas))
    best = idx + 1
    comp = np.where(labels == best, 1, 0).astype("uint8")
    return comp, int(areas[idx]), num - 1


def _component_geojson(comp_mask, transform, src_crs):
    """单个连通域掩膜 → 4326 GeoJSON Polygon（含简化 + 拓扑净化)，rasterio shapes 取最大面，失败返回 None。"""
    from rasterio.features import shapes as rio_shapes

    from shapely.geometry import shape
    from shapely.geometry.polygon import orient

    from .geometry_clean import purify_geometry

    polys = []
    for geom, val in rio_shapes(comp_mask, mask=comp_mask.astype(bool), transform=transform):
        if val == 1 and geom["type"] == "Polygon":
            try:
                polys.append(transform_geom(src_crs, "EPSG:4326", geom))
            except Exception:  # noqa: BLE001 —— 重投影失败保留原始几何
                polys.append(geom)
    if not polys:
        return None
    try:
        best = max(polys, key=lambda g: shape(g).area)
        poly = orient(shape(best).simplify(0.0001, preserve_topology=True))
        # 拓扑净化（单一出口，add/modify/scan 全收敛于此）：修自相交/剔退化残片，
        # 恶化则丢弃（返回 None → 调用方按「未检测到」降级视觉兜底）。
        poly = purify_geometry(
            poly,
            min_area_deg2=getattr(settings, "VECTOR_CLEAN_MIN_AREA_DEG2", 1e-9),
            max_sliver_ratio=getattr(settings, "VECTOR_CLEAN_MAX_SLIVER_RATIO", 0.02),
        )
        return poly.__geo_interface__ if poly is not None else None
    except Exception:  # noqa: BLE001
        return None


def _feature_geojson(comp, transform, src_crs):
    """最大连通域 → 4326 GeoJSON Polygon（含简化），失败返回 None（兼容原单面测量）。"""
    return _component_geojson(comp, transform, src_crs)
