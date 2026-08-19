"""vlm_vector agent（vlm_vector）专用工具集（含执行实现）。

对照「矢量编辑工具契约」：
- `get_extent` / `view_region`：范围与区域复核；
- `add_vector(bbox, attributes)` / `delete_vector(id)` / `modify_vector(id, geometry, attributes)`：
  VLM 语义判断 + 本机几何（几何由 `apps.foundation.geo.featuremask.measure_feature_region`
  像素检测生成，VLM 只回传 bbox/id、绝不回显坐标，避免撑爆上下文；attributes 由 VLM 提供，
  落到 GeoJSON properties）；
- `finalize_polygon`：只做声明（收敛标记由 agent 编排识别，等价于契约中「返回空数组 []」）。

面集由本机维护：`ctx["polys"]`（shapely 多边形列表）+ `ctx["props"]`（平行属性列表），
run 就地增删改；ctx 由 vlm_vector agent 注入（tif_path/module/polys/props）。

`allowed_agents=("vlm_vector",)`；`allowed_models=None`（不限 VLM，默认 qwen3-vl-plus）。
"""
import logging

from apps.foundation.geo.featuremask import measure_feature_region
from apps.foundation.geo.raster import tif_bounds_4326

from .base import Tool

logger = logging.getLogger(__name__)


# ---------------- 公共小工具 ----------------
def _normalize_bbox(raw):
    """字符串/列表 → [minlon,minlat,maxlon,maxlat] float；非法返回 None。"""
    if isinstance(raw, (list, tuple)):
        parts = list(raw)
    elif isinstance(raw, str):
        parts = [p.strip() for p in raw.split(",")]
    else:
        return None
    if len(parts) != 4:
        return None
    try:
        vals = [float(p) for p in parts]
    except (TypeError, ValueError):
        return None
    w, s, e, n = vals
    if not (-180 <= w <= 180 and -180 <= e <= 180 and -90 <= s <= 90 and -90 <= n <= 90):
        return None
    if w >= e or s >= n:
        return None
    return vals


def _format_bbox(vals):
    return ",".join(f"{v:.6f}" for v in vals)


def _normalize_index(raw, count):
    """id/索引（字符串或整数）→ 合法索引；非法返回 None。"""
    if isinstance(raw, str):
        try:
            raw = int(raw.strip())
        except (TypeError, ValueError):
            return None
    if not isinstance(raw, int) or not (0 <= raw < count):
        return None
    return raw


def _polygon_summary(polys, props=None):
    """面集摘要（数量 + 各面 id/近似中心/范围/属性），供 VLM 判断面集状态，不塞坐标。"""
    summary = []
    props = props or []
    for i, p in enumerate(list(polys) if polys is not None else []):
        try:
            bounds = list(p.bounds)  # (minx,miny,maxx,maxy)
            cx = round((bounds[0] + bounds[2]) / 2, 5)
            cy = round((bounds[1] + bounds[3]) / 2, 5)
            item = {"id": str(i), "center": [cx, cy], "extent": [round(v, 5) for v in bounds]}
            if i < len(props) and props[i]:
                item["properties"] = props[i]
            summary.append(item)
        except Exception:  # noqa: BLE001
            continue
    return summary


def _measure_summary(tif_path, module, bbox):
    """measure_feature_region 的轻量摘要：只保留 VLM 需要的字段，丢弃完整 polygon 几何。

    完整 polygon_geojson 坐标数组可能数千行，回灌 tool 结果会撑爆 VLM 上下文
    （实测超 260096 token 输入上限）；v2 特征掩膜从 measure_feature_region 直接取完整结果。
    """
    out = measure_feature_region(str(tif_path), bbox, module)
    keys = ("ok", "degraded", "index", "feature", "feature_bbox_4326", "feature_fraction",
            "confidence", "reason", "stats")
    return {k: out[k] for k in keys if k in out}


def _normalize_attributes(raw):
    """VLM 提供的属性字典 → dict（保证含 class/confidence 键）；非法返回 None。"""
    if not isinstance(raw, dict):
        return None
    props = dict(raw)
    if "class" not in props and "类别" not in props and "label" not in props:
        props["class"] = "target"
    props.setdefault("confidence", 0.9)
    return props


# ---------------- 工具定义 ----------------
class GetExtentTool(Tool):
    name = "get_extent"
    allowed_agents = ("vlm_vector",)

    def __init__(self):
        super().__init__(
            name=self.name,
            description="获取影像全幅范围（EPSG:4326）与像素尺寸",
            parameters={"type": "object", "properties": {}, "required": []},
            allowed_agents=self.allowed_agents,
        )

    def run(self, args, ctx):
        import rasterio

        tif_path = ctx["tif_path"]
        bbox = tif_bounds_4326(str(tif_path))
        dims = {}
        try:
            with rasterio.open(tif_path) as ds:
                dims = {"width": ds.width, "height": ds.height}
        except Exception:  # noqa: BLE001
            pass
        return {"bbox_4326": bbox, **dims}


class ViewRegionTool(Tool):
    name = "view_region"
    allowed_agents = ("vlm_vector",)

    def __init__(self):
        super().__init__(
            name=self.name,
            description="查看指定 bbox 区域的像素测量摘要（目标特征外接框/占比），用于确认该处是否属于目标特征",
            parameters={
                "type": "object",
                "properties": {
                    "bbox": {"type": "string", "description": "minlon,minlat,maxlon,maxlat（EPSG:4326）"},
                },
                "required": ["bbox"],
            },
            allowed_agents=self.allowed_agents,
        )

    def run(self, args, ctx):
        bbox = _normalize_bbox(args.get("bbox"))
        if bbox is None:
            return {"error": "bbox 非法"}
        out = _measure_summary(ctx["tif_path"], ctx["module"], bbox)
        out["bbox"] = _format_bbox(bbox)
        out["note"] = "区域摘要已返回；图像回灌为后续增强，当前为像素测量结果"
        return out


class AddVectorTool(Tool):
    """add_vector(bbox, attributes)：VLM 指定 bbox → 本机检测特征面 → 加入面集。"""

    name = "add_vector"
    allowed_agents = ("vlm_vector",)

    def __init__(self):
        super().__init__(
            name=self.name,
            description="新增矢量要素：给出目标 bbox（minlon,minlat,maxlon,maxlat，EPSG:4326），"
                        "本机在 bbox 区域做像素检测生成贴合影像的特征面几何后加入面集"
                        "（用于补齐漏加的目标特征面；VLM 只需回传 bbox 与 attributes，几何由本机生成），"
                        "attributes 属性字典（含 class、confidence，可选 change_type 等）落到 GeoJSON properties",
            parameters={
                "type": "object",
                "properties": {
                    "bbox": {"type": "string", "description": "minlon,minlat,maxlon,maxlat（EPSG:4326）"},
                    "attributes": {"type": "object",
                                   "description": "属性字典（含 class、confidence，可选 change_type 等）"},
                },
                "required": ["bbox"],
            },
            allowed_agents=self.allowed_agents,
        )

    def run(self, args, ctx):
        polys = ctx["polys"]
        props = ctx["props"]
        bbox = _normalize_bbox(args.get("bbox"))
        if bbox is None:
            return {"error": "bbox 非法", "polygon_count": len(polys),
                    "polygons": _polygon_summary(polys, props)}
        out = _measure_summary(ctx["tif_path"], ctx["module"], bbox)
        out["bbox"] = _format_bbox(bbox)
        added = None
        if out.get("ok") and out.get("feature_bbox_4326"):
            # 用像素检测出的特征外接框构造矩形面（简化：featuremask 的 polygon 已在上层丢弃，
            # 此处用特征 bbox 矩形作为新面，足够贴合目标特征区域）
            try:
                from shapely.geometry import box
                w, s, e, n = out["feature_bbox_4326"]
                added = box(w, s, e, n)
                polys.append(added)
                props.append(_normalize_attributes(args.get("attributes")))
            except Exception:  # noqa: BLE001
                added = None
        out["added"] = added is not None
        out["polygon_count"] = len(polys)
        out["polygons"] = _polygon_summary(polys, props)
        return out


class DeleteVectorTool(Tool):
    """delete_vector(id)：按 id（面集索引）删除多余面。"""

    name = "delete_vector"
    allowed_agents = ("vlm_vector",)

    def __init__(self):
        super().__init__(
            name=self.name,
            description="删除指定 id（面集索引，从 0 开始，见面集摘要）的矢量要素（多余面/误识别/"
                        "无关区域，如陆地/岛屿/云等非目标区域），删除后后续面索引自动前移",
            parameters={
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "矢量要素 id（面集索引，从 0 开始，见面集摘要）"},
                },
                "required": ["id"],
            },
            allowed_agents=self.allowed_agents,
        )

    def run(self, args, ctx):
        polys = ctx["polys"]
        props = ctx["props"]
        idx = _normalize_index(args.get("id"), len(polys))
        if idx is None:
            return {"error": f"id {args.get('id')!r} 非法（面集共 {len(polys)} 个）", "polygon_count": len(polys),
                    "polygons": _polygon_summary(polys, props)}
        removed = polys.pop(idx)
        removed_props = props.pop(idx) if idx < len(props) else None
        return {"removed_id": idx, "removed_extent": list(removed.bounds),
                "removed_properties": removed_props, "polygon_count": len(polys),
                "polygons": _polygon_summary(polys, props)}


class ModifyVectorTool(Tool):
    """modify_vector(id, geometry=None, attributes=None)：修改指定 id 的几何或属性，至少一项。

    geometry 以 bbox 形式传入（本机重新像素检测，替换该面几何）；attributes 合并更新属性。
    """

    name = "modify_vector"
    allowed_agents = ("vlm_vector",)

    def __init__(self):
        super().__init__(
            name=self.name,
            description="修改指定 id（面集索引）的几何或属性，至少提供一个修改项："
                        "geometry 传目标 bbox（本机重新像素检测替换该面几何，使边界贴合影像实际地物）；"
                        "attributes 传属性字典（含 class、confidence，可选 change_type 等）合并更新",
            parameters={
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "矢量要素 id（面集索引，从 0 开始，见面集摘要）"},
                    "geometry": {"type": "string",
                                 "description": "（可选）目标 bbox minlon,minlat,maxlon,maxlat（EPSG:4326），本机重新检测替换几何"},
                    "attributes": {"type": "object",
                                   "description": "（可选）属性字典，合并更新（含 class、confidence，可选 change_type 等）"},
                },
                "required": ["id"],
            },
            allowed_agents=self.allowed_agents,
        )

    def run(self, args, ctx):
        polys = ctx["polys"]
        props = ctx["props"]
        idx = _normalize_index(args.get("id"), len(polys))
        if idx is None:
            return {"error": f"id {args.get('id')!r} 非法（面集共 {len(polys)} 个）", "polygon_count": len(polys),
                    "polygons": _polygon_summary(polys, props)}
        bbox = _normalize_bbox(args.get("geometry") or args.get("bbox"))
        attrs = args.get("attributes")
        changed = []
        if bbox is not None:
            out = _measure_summary(ctx["tif_path"], ctx["module"], bbox)
            out["bbox"] = _format_bbox(bbox)
            if out.get("ok") and out.get("feature_bbox_4326"):
                try:
                    from shapely.geometry import box
                    w, s, e, n = out["feature_bbox_4326"]
                    polys[idx] = box(w, s, e, n)
                    changed.append("geometry")
                except Exception:  # noqa: BLE001
                    pass
        else:
            out = {}
        if attrs is not None:
            if isinstance(attrs, dict):
                old = props[idx] if idx < len(props) and props[idx] else {}
                merged = {**old, **attrs}
                merged.setdefault("class", old.get("class", "target"))
                while len(props) <= idx:
                    props.append(None)
                props[idx] = merged
                changed.append("attributes")
            else:
                out.setdefault("error", "attributes 必须为对象")
        if not changed:
            out.setdefault("error", "未提供 geometry（bbox）或 attributes 修改项")
        out["changed"] = changed
        out["polygon_count"] = len(polys)
        out["polygons"] = _polygon_summary(polys, props)
        return out


class FinalizePolygonTool(Tool):
    """finalize 只做声明：收敛标记（finalized）由 vlm_vector agent 编排识别，见 §8.4。

    对应契约中「无需修改返回空数组 []」的提交动作。
    """

    name = "finalize_polygon"
    allowed_agents = ("vlm_vector",)

    def __init__(self):
        super().__init__(
            name=self.name,
            description="确认当前参照面集无漏加/多余（等价于无需修改返回空数组），提交最终面集并结束修正流程",
            parameters={
                "type": "object",
                "properties": {
                    "note": {"type": "string", "description": "修正说明（可选）"},
                },
                "required": [],
            },
            allowed_agents=self.allowed_agents,
        )

    def run(self, args, ctx):
        return {"ok": True}
