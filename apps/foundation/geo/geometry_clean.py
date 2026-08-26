"""勾画面几何拓扑净化（纯函数，shapely 进程内，不 shell ogr2ogr/gdal_calc）。

统一「add/modify/scan 产生的矢量面」的几何合法性：
- 无效几何修复（自相交/触边等 → buffer(0)；仍不行 → 丢弃）；
- 去除退化残片（面积为 0/负/NaN、小于最小面积阈值、过薄尖刺）；
- 供 `featuremask._component_geojson`（单一出口）与 vlm_vector 勾画循环收尾共用。

设计：本模块不 import django，阈值由调用方传入（保持纯函数、可单测）。
度单位随几何 CRS（此处基本面集为 EPSG:4326，面积≈ deg²）。
"""
from __future__ import annotations

import math


def _valid_positive_area(poly) -> bool:
    """几何非空、面积有限且 > 0（NaN/负/0 视为退化）。"""
    if poly is None or getattr(poly, "is_empty", True):
        return False
    try:
        area = poly.area
    except Exception:  # noqa: BLE001
        return False
    return bool(math.isfinite(area)) and area > 0


def _is_thin_sliver(poly, *, min_area_deg2, max_sliver_ratio) -> bool:
    """过薄尖刺/零宽残片：面积已跌破下限，且宽高比极不对称（bbox 几乎成线）。

    与 min_area 双保险，避免误伤细长但真实的水体（真实细河面积仍显著 > 下限）。
    """
    if not (min_area_deg2 and max_sliver_ratio and max_sliver_ratio > 0):
        return False
    if poly.area >= min_area_deg2:
        return False
    try:
        minx, miny, maxx, maxy = poly.bounds
        bw, bh = abs(maxx - minx), abs(maxy - miny)
        bbox_area = bw * bh
        if bbox_area <= 0:
            return True
        # 两者皆极小（bbox 塌缩为线）+ 面积占 bbox 过小 → 退化窄条
        if max(bw, bh) <= 0:
            return True
        if poly.area / bbox_area < max_sliver_ratio and bw * bh < min_area_deg2 * 10:
            return True
    except Exception:  # noqa: BLE001
        return False
    return False


def purify_geometry(poly, *, min_area_deg2=None, max_sliver_ratio=None,
                    repair_steps=2):
    """单个多边形净化：修复无效 → 剔退化残片 → 返回合法 poly；不可救返回 None。

    min_area_deg2：最小面积（deg²），低于则丢弃（cull 像素级噪声碎斑）；
    max_sliver_ratio：过薄尖刺判定的 bbox 面积占比下限（与 min_area 双保险）。
    """
    if not _valid_positive_area(poly):
        return None
    # 1) 无效几何修复：buffer(0) 清自相交/触边；仍无效按简化后 buffer 再试
    for _ in range(repair_steps):
        if poly.is_valid:
            break
        try:
            repaired = poly.buffer(0)
        except Exception:  # noqa: BLE001
            repaired = None
        if repaired is None or repaired.is_empty:
            return None
        if repaired.is_valid:
            poly = repaired
            break
        # 再给一次机会：先简化吸掉窄条拓扑瑕疵，再 buffer
        try:
            poly = repaired.simplify(0.0001, preserve_topology=True).buffer(0)
        except Exception:  # noqa: BLE001
            return None
    if not poly.is_valid or not _valid_positive_area(poly):
        return None
    # 2) 退化残片：面积跌破 min_area_deg2 直接视为像素级噪声碎斑丢弃（与形状无关）；
    #    面积达标的再按过薄尖刺（sliver 占比）剔除。
    if min_area_deg2 and poly.area < min_area_deg2:
        return None
    if _is_thin_sliver(poly, min_area_deg2=min_area_deg2,
                       max_sliver_ratio=max_sliver_ratio):
        return None
    return poly


def purify_polys(polys, *, min_area_deg2=None, max_sliver_ratio=None,
                 repair_steps=2):
    """批量净化，返回 (kept_polys, kept_indices)。

    kept_indices 供调用方**平行属性列表 props** 同步裁剪（polys/props 需保持同序）。
    丢弃的面不保留索引。
    """
    kept_polys: list = []
    kept_indices: set[int] = set()
    for i, p in enumerate(polys or []):
        q = purify_geometry(p, min_area_deg2=min_area_deg2,
                            max_sliver_ratio=max_sliver_ratio,
                            repair_steps=repair_steps)
        if q is not None:
            kept_polys.append(q)
            kept_indices.add(i)
    return kept_polys, kept_indices


def geojson_clean(feature_collection: str, **kwargs) -> str:
    """GeoJSON FeatureCollection 字符串整体净化（vlm 从零勾画返回前兜底）。

    逐面 purify，剔除退化面并覆写 geometry；失败/无 shapely 原样返回（不抛）。
    """
    import json

    try:
        from shapely.geometry import shape as _shape
    except Exception:  # noqa: BLE001
        _shape = None
    if not feature_collection or not _shape:
        return feature_collection
    try:
        data = json.loads(feature_collection)
        feats = data.get("features") if isinstance(data, dict) else None
        if not isinstance(feats, list):
            return feature_collection
        out = []
        for f in feats:
            g = f.get("geometry")
            if not g:
                continue
            try:
                p = _shape(g)
            except Exception:  # noqa: BLE001
                continue
            q = purify_geometry(p, **kwargs)
            if q is None:
                continue
            f["geometry"] = q.__geo_interface__
            out.append(f)
        data["features"] = out
        return json.dumps(data, ensure_ascii=False)
    except Exception:  # noqa: BLE001
        return feature_collection


__all__ = ["purify_geometry", "purify_polys", "geojson_clean"]