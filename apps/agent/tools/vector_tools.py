"""vlm_vector agent（vlm_vector）专用工具集（含执行实现）。

- `get_extent` / `view_region` / `add_feature` / `remove_feature`：VLM 语义判断 +
  本机几何（几何由 `apps.foundation.geo.featuremask.measure_feature_region` 像素检测
  生成，VLM 只回传工具调用、绝不回显坐标，避免撑爆上下文）；
- `finalize_polygon`：只做声明（收敛标记由 agent 编排识别，见 §8.4 挂起-恢复设计），
  run 兜底返回 ok。

面集由本机维护：`ctx["polys"]`（shapely 多边形列表），run 就地增删；
ctx 由 vlm_vector agent 注入（tif_path/module/polys）。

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


def _polygon_summary(polys):
    """面集摘要（数量 + 各面近似中心/范围），供 VLM 判断面集状态，不塞坐标。"""
    summary = []
    for i, p in enumerate(list(polys) if polys is not None else []):
        try:
            bounds = list(p.bounds)  # (minx,miny,maxx,maxy)
            cx = round((bounds[0] + bounds[2]) / 2, 5)
            cy = round((bounds[1] + bounds[3]) / 2, 5)
            summary.append({"index": i, "center": [cx, cy], "extent": [round(v, 5) for v in bounds]})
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


class AddFeatureTool(Tool):
    """VLM 指定 bbox → 本机 measure_feature_region 检测特征面 → 加入面集（ctx["polys"]）。"""

    name = "add_feature"
    allowed_agents = ("vlm_vector",)

    def __init__(self):
        super().__init__(
            name=self.name,
            description="在指定 bbox 区域检测目标特征面并加入参照面集（用于补齐漏加的水体/植被等面）",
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
        polys = ctx["polys"]
        bbox = _normalize_bbox(args.get("bbox"))
        if bbox is None:
            return {"error": "bbox 非法", "polygon_count": len(polys), "polygons": _polygon_summary(polys)}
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
            except Exception:  # noqa: BLE001
                added = None
        out["added"] = added is not None
        out["polygon_count"] = len(polys)
        out["polygons"] = _polygon_summary(polys)
        return out


class RemoveFeatureTool(Tool):
    name = "remove_feature"
    allowed_agents = ("vlm_vector",)

    def __init__(self):
        super().__init__(
            name=self.name,
            description="按索引移除参照面集中的多余面（误识别/无关区域）",
            parameters={
                "type": "object",
                "properties": {
                    "index": {"type": "integer", "description": "面集索引（从 0 开始，见面集摘要）"},
                },
                "required": ["index"],
            },
            allowed_agents=self.allowed_agents,
        )

    def run(self, args, ctx):
        polys = ctx["polys"]
        idx = args.get("index")
        if isinstance(idx, str):
            try:
                idx = int(idx)
            except ValueError:
                idx = None
        if not isinstance(idx, int) or not (0 <= idx < len(polys)):
            return {"error": f"索引 {idx} 非法（面集共 {len(polys)} 个）", "polygon_count": len(polys),
                    "polygons": _polygon_summary(polys)}
        removed = polys.pop(idx)
        return {"removed_index": idx, "removed_extent": list(removed.bounds), "polygon_count": len(polys),
                "polygons": _polygon_summary(polys)}


class FinalizePolygonTool(Tool):
    """finalize 只做声明：收敛标记（finalized）由 vlm_vector agent 编排识别，见 §8.4。"""

    name = "finalize_polygon"
    allowed_agents = ("vlm_vector",)

    def __init__(self):
        super().__init__(
            name=self.name,
            description="确认当前参照面集无漏加/多余，提交最终面集并结束修正流程",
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
