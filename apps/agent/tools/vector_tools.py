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

from apps.foundation.geo.featuremask import measure_feature_region, measure_feature_regions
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


def _measure_summary(tif_path, module, bbox, *, out=None, index=None,
                     index_threshold=None, class_type=None):
    """measure_feature_region 的轻量摘要：只保留 VLM 需要的字段，丢弃完整 polygon 几何。

    完整 polygon_geojson 坐标数组可能数千行，回灌 tool 结果会撑爆 VLM 上下文
    （实测超 260096 token 输入上限）；v2 特征掩膜从 measure_feature_region 直接取完整结果。
    用已算好的精确几何现算 area_deg2/perimeter_deg/centroid 三个标量后**丢坐标**，供 VLM
    甄别候选面——坐标仍只进服务端面集、绝不回灌模型（守「面集本机维护」红线）。
    index/index_threshold/class_type 透传给 measure_feature_region（阈值收紧扳手）。
    """
    if out is None:
        out = measure_feature_region(str(tif_path), bbox, module,
                                     index=index, index_threshold=index_threshold,
                                     class_type=class_type)
    keys = ("ok", "degraded", "index", "index_threshold", "class_type", "feature",
            "feature_bbox_4326", "feature_fraction", "confidence", "reason",
            "suspicious", "suspicious_reason", "stats")
    summary = {k: out[k] for k in keys if k in out}
    geom = out.get("polygon_geojson")
    if geom:
        try:
            from shapely.geometry import shape

            p = shape(geom)
            summary["area_deg2"] = round(p.area, 10)
            summary["perimeter_deg"] = round(p.length, 8)
            summary["centroid"] = [round(v, 6) for v in p.centroid.coords[0]]
        except Exception:  # noqa: BLE001 —— 标量为可选增强，失败不影响回灌
            pass
    return summary


def _normalize_attributes(raw):
    """VLM 提供的属性字典 → dict（保证含 class/confidence 键）；非法返回 None。"""
    if not isinstance(raw, dict):
        return None
    props = dict(raw)
    if "class" not in props and "类别" not in props and "label" not in props:
        props["class"] = "target"
    props.setdefault("confidence", 0.9)
    return props


def _opt_threshold(raw):
    """index_threshold（字符串/数字）→ float；缺省/非法返回 None（交给本机 Otsu）。"""
    if raw in (None, ""):
        return None
    try:
        v = float(raw)
    except (TypeError, ValueError):
        return None
    return v if v > -1.0 and v < 1.0 else None


def _opt_class(raw):
    """class_type（字符串）→ 合法值 water/crop/forest；缺省/非法返回 None。"""
    if isinstance(raw, str):
        v = raw.strip().lower()
        if v in ("water", "crop", "forest"):
            return v
    return None


def _resolve_class(module, raw):
    """最终光谱类：VLM 显式 class_type 优先；缺省回退模块知识卡默认（问题 2）。"""
    ct = _opt_class(raw)
    if ct is not None:
        return ct
    try:
        from apps.foundation.geo.outlines import class_type

        return class_type(module)
    except Exception:  # noqa: BLE001 —— 知识卡不可用回退 None（本机自动选指数）
        return None


def _screening_note(module):
    """模块感知的「判误检 + 收紧」note（写死水体场景的替代，问题 2）。"""
    try:
        from apps.foundation.geo.outlines import screening_text

        return screening_text(module)
    except Exception:  # noqa: BLE001 —— 知识卡不可用回退泛化句
        return (
            "确为误报用 delete_vector(id)，边界过度膨胀用 modify_vector 传更高 "
            "index_threshold 收紧；拿不准先 visualize_polygon 看局部图再判。不要回显坐标。"
        )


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
                        "attributes 属性字典（含 class、confidence，可选 change_type 等）落到 GeoJSON properties。"
                        "可选 class_type（water/crop/forest）指定目标类以选正确光谱指数；"
                        "可选 index_threshold（如 0.4）显式收紧/放宽二值阈值（范围过大→调高以贴合水面，"
                        "漏弱信号→调低放宽）；漏检需要先看局部图时用 visualize_polygon",
            parameters={
                "type": "object",
                "properties": {
                    "bbox": {"type": "string", "description": "minlon,minlat,maxlon,maxlat（EPSG:4326）"},
                    "class_type": {"type": "string",
                                   "description": "（可选）目标类别：water（水体）/crop（耕地）/forest（林地），用于选择光谱指数"},
                    "index_threshold": {"type": "number",
                                        "description": "（可选）显式二值阈值（原始指数尺度，如 mndwi>0.4）；不传则按模块自动 Otsu"},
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
        it = _opt_threshold(args.get("index_threshold"))
        ct = _resolve_class(ctx["module"], args.get("class_type"))
        out = measure_feature_region(str(ctx["tif_path"]), bbox, ctx["module"],
                                     index_threshold=it, class_type=ct)
        summary = _measure_summary(ctx["tif_path"], ctx["module"], bbox, out=out,
                                   index_threshold=it, class_type=ct)
        summary["bbox"] = _format_bbox(bbox)
        added = False
        geom = out.get("polygon_geojson")
        if out.get("ok") and geom:
            # 用像素检测出的**精确多边形**（贴合影像边缘）作为新面，而非特征外接框矩形——
            # featuremask 已矢量化出真实形状（简化 0.0001），入库使边界贴合实际地物，
            # 根治「add 只画包围盒矩形」的精度泄漏。
            try:
                from shapely.geometry import shape

                poly = shape(geom)
                if not poly.is_empty:
                    polys.append(poly)
                    props.append(_normalize_attributes(args.get("attributes")))
                    added = True
            except Exception:  # noqa: BLE001
                added = False
        summary["added"] = added
        summary["polygon_count"] = len(polys)
        summary["polygons"] = _polygon_summary(polys, props)
        return summary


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
                        "边界过度膨胀时传 index_threshold 收紧（如 0.4）根治范围过大；"
                        "attributes 传属性字典（含 class、confidence，可选 change_type 等）合并更新",
            parameters={
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "矢量要素 id（面集索引，从 0 开始，见面集摘要）"},
                    "geometry": {"type": "string",
                                 "description": "（可选）目标 bbox minlon,minlat,maxlon,maxlat（EPSG:4326），本机重新检测替换几何"},
                    "index_threshold": {"type": "number",
                                        "description": "（可选）收紧/放宽二值阈值（原始指数尺度，如 mndwi 从 0.2 提到 0.4 收进河谷），范围过大时给出"},
                    "class_type": {"type": "string",
                                   "description": "（可选）目标类别 water/crop/forest，用于选择光谱指数"},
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
        it = _opt_threshold(args.get("index_threshold"))
        ct = _resolve_class(ctx["module"], args.get("class_type"))
        attrs = args.get("attributes")
        changed = []
        out = {}
        if bbox is not None:
            out = measure_feature_region(str(ctx["tif_path"]), bbox, ctx["module"],
                                         index_threshold=it, class_type=ct)
            out["bbox"] = _format_bbox(bbox)
            if out.get("ok"):
                # 用精确多边形替换面几何（贴合影像边缘），根治「modify 只画包围盒矩形」
                # 精度泄漏,也支持传入 index_threshold 收紧阈值根治「Otsu 一刀切范围过大」；
                # 无精确几何时降级为特征外接框矩形（保底不覆盖丢失）。
                poly = None
                if out.get("polygon_geojson"):
                    try:
                        from shapely.geometry import shape

                        p = shape(out["polygon_geojson"])
                        if not p.is_empty:
                            poly = p
                    except Exception:  # noqa: BLE001
                        poly = None
                if poly is None and out.get("feature_bbox_4326"):
                    from shapely.geometry import box

                    w, s, e, n = out["feature_bbox_4326"]
                    poly = box(w, s, e, n)
                if poly is not None:
                    polys[idx] = poly
                    changed.append("geometry")
            # 回灌模型的 out 必须是轻量摘要（剥离 polygon_geojson 坐标，防撑爆上下文）
            out = _measure_summary(ctx["tif_path"], ctx["module"], bbox, out=out,
                                   index_threshold=it, class_type=ct)
            out["bbox"] = _format_bbox(bbox)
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


class ScanFeaturesTool(Tool):
    """scan_features(bbox, max_polys)：场景级批量提案。

    在指定 bbox 内用像素检测一次性找出前 N 个目标特征**精确多边形**（贴合影像边缘，
    非外接框矩形）并**全部直接加入面集**（commit-on-scan），返回各候选面轻量摘要供 VLM
    甄别——无需再从零逐个 bbox 去猜 add_vector。VLM 视角 =「CV 批量提案，我更删改」。
    """

    name = "scan_features"
    allowed_agents = ("vlm_vector",)

    def __init__(self):
        super().__init__(
            name=self.name,
            description="场景级批量检测：在指定 bbox 范围内经像素检测一次性找出前 max_polys 个"
                        "目标特征候选面并**全部加入面集**（每面为贴合影像边缘的精确多边形，非外接框矩形），"
                        "返回各候选面摘要（id/范围/面积/质心/占比/置信度）；bbox 缺省为影像全幅。"
                        "随后请用 delete_vector(modify_vector) 甄别误报(修正边界)，最后 finalize_polygon 提交。"
                        "非常适合参照面为空时从零勾画、或大面积补漏：一次调用替代逐个 add_vector。",
            parameters={
                "type": "object",
                "properties": {
                    "bbox": {"type": "string",
                             "description": "（可选）minlon,minlat,maxlon,maxlat（EPSG:4326），缺省影像全幅；建议先 get_extent 了解范围"},
                    "max_polys": {"type": "integer",
                                  "description": "（可选）本次最多返回的候选面个数（默认 6，上限 30）"},
                    "class_type": {"type": "string",
                                   "description": "（可选）目标类别 water/crop/forest，用于选择光谱指数"},
                    "index_threshold": {"type": "number",
                                        "description": "（可选）显式二值阈值（原始指数尺度），收紧/放宽误检与漏检"},
                    "min_area_frac": {"type": "number",
                                      "description": "（可选）候选面最小占比下限（0~1），用于剔除过小噪点斑块；不传则保留全部连通域"},
                    "adaptive": {"type": "boolean",
                                 "description": "（可选，默认 true）是否启用窄水体自适应阈值：分块局部放宽 + 闭运算桥接细支流，"
                                                "宁多勿漏但候选会偏多（尤其细长/断开的小水体），需配合 visualize_polygon 核验甄别"},
                },
                "required": [],
            },
            allowed_agents=self.allowed_agents,
        )

    def run(self, args, ctx):
        polys = ctx["polys"]
        props = ctx["props"]

        if args.get("bbox") not in (None, ""):
            bbox = _normalize_bbox(args.get("bbox"))
        else:
            bbox = None
        try:
            max_polys = int(args.get("max_polys") or 6)
        except (TypeError, ValueError):
            max_polys = 6
        max_polys = max(1, min(max_polys, 30))
        it = _opt_threshold(args.get("index_threshold"))
        ct = _resolve_class(ctx["module"], args.get("class_type"))
        maf = _opt_threshold(args.get("min_area_frac"))
        if maf is not None:
            maf = max(0.0, min(1.0, maf))
        adapt = bool(args.get("adaptive", True))
        if bbox is None:
            # 缺省全幅：与 get_extent 同源（影像 4326 外接框）
            try:
                bbox = list(tif_bounds_4326(str(ctx["tif_path"])))
            except Exception:  # noqa: BLE001
                bbox = None
        if bbox is None:
            return {"error": "bbox 非法", "polygon_count": len(polys),
                    "polygons": _polygon_summary(polys, props)}
        regions = measure_feature_regions(
            str(ctx["tif_path"]), bbox, ctx["module"], max_features=max_polys,
            min_area_frac=maf, index_threshold=it, class_type=ct, adaptive=adapt,
        )
        candidates = []
        for r in regions:
            try:
                from shapely.geometry import shape

                p = shape(r["polygon_geojson"])
                if p.is_empty:
                    continue
                polys.append(p)
                props.append({"class": ct or "target", "confidence": r.get("confidence", 0.8),
                              "source": "scan"})
                candidates.append({
                    "id": str(len(polys) - 1),
                    "bbox": _format_bbox(r["bbox_4326"]),
                    "area_deg2": r.get("area_deg2"),
                    "centroid": r.get("centroid"),
                    "fraction": r.get("fraction"),
                    "confidence": r.get("confidence"),
                    "suspicious": r.get("suspicious", False),
                })
            except Exception:  # noqa: BLE001 —— 单个候选失败不影响其余
                continue
        return {
            "added": len(candidates),
            "candidates": candidates,
            "bbox": _format_bbox(bbox),
            "polygon_count": len(polys),
            "polygons": _polygon_summary(polys, props),
            "note": f"候选面已加入面集（adaptive={adapt}：窄目标局部阈值已保留细弱候选）。宁多勿漏——面积小/占比低多为细弱目标而非误报，"
                    f"按 area_deg2/fraction 拿不准时先 visualize_polygon(该候选 bbox) 看局部放大图再判。"
                    f"{_screening_note(ctx['module'])}",
        }


class VisualizePolygonTool(Tool):
    """visualize_polygon(bbox, overlap)：生成本地局部裁剪**放大图**（可叠当前面），供 VLM 视觉复核。

    关键桥：VLM 在全图降采样里看不见的小支流/边界细节，经 bbox 裁剪后在局部以接近全分辨率
    渲染（bbox 越小分辨率越高）。**不破坏「坐标不进模型」红线**：坐标由本机维护，图 / bbox /
    摘要三类信息给 VLM，几何绝不回显。
    """

    name = "visualize_polygon"
    allowed_agents = ("vlm_vector",)

    def __init__(self):
        super().__init__(
            name=self.name,
            description="查看**局部放大视图**：按 bbox（缺省影像全幅）裁剪影像并渲染成分辨率更高的"
                        "局部图，可视地核对目标特征（是否漏检/边界是否贴合/是否误包山坡），并叠加当前面集"
                        "（overlap=true，红面）供对照。可选 index（ndwi/mndwi/ndvi）把 RGB 换成**光谱指数**"
                        "灰阶切片（水体/植被信号在指数上对比更鲜明，细弱河道/泥沙水色更易分辨，止住误勾）。"
                        "置信度低或按摘要难以判断某处是否属目标时，先调用本工具看局部图再决定增删改；"
                        "不要回显/猜测坐标。图像会作为后续一条图片消息返回给模型",
            parameters={
                "type": "object",
                "properties": {
                    "bbox": {"type": "string",
                             "description": "（可选）minlon,minlat,maxlon,maxlat（EPSG:4326），缺省影像全幅；bbox 越小局部放大倍数越高"},
                    "overlap": {"type": "boolean",
                                "description": "（可选，默认 true）是否叠加当前面集（红面）到局部图上"},
                    "max_dim": {"type": "integer",
                                "description": "（可选）局部图最长边像素（默认 768，范围 256~1536）"},
                    "index": {"type": "string", "enum": ["ndwi", "mndwi", "ndvi"],
                              "description": "（可选）切到光谱指数灰阶切片渲染：水体类（water）用 mndwi（优先）/ndwi，"
                                             "植被类（crop/forest）用 ndvi。用于 RGB 难分辨细弱目标/判断某处是否真水体时"},
                },
                "required": [],
            },
            allowed_agents=self.allowed_agents,
        )

    def run(self, args, ctx):
        from apps.foundation.geo.raster import render_index_overlay, render_overlay_crop

        polys = ctx["polys"]
        if args.get("bbox") not in (None, ""):
            bbox = _normalize_bbox(args.get("bbox"))
        else:
            bbox = None
        if bbox is None:
            try:
                bbox = list(tif_bounds_4326(str(ctx["tif_path"])))
            except Exception:  # noqa: BLE001
                bbox = None
        if bbox is None:
            return {"error": "bbox 非法", "polygon_count": len(polys),
                    "polygons": _polygon_summary(polys, ctx["props"])}
        try:
            max_dim = int(args.get("max_dim") or 768)
        except (TypeError, ValueError):
            max_dim = 768
        max_dim = max(256, min(max_dim, 1536))
        overlap = bool(args.get("overlap", True))
        index = args.get("index")
        if isinstance(index, str):
            index = index.strip().lower()
        index = index if index in ("ndwi", "mndwi", "ndvi") else None
        try:
            if index:
                jpeg = render_index_overlay(str(ctx["tif_path"]), bbox, index,
                                            polys if overlap else None, max_dim=max_dim)
            else:
                jpeg = render_overlay_crop(str(ctx["tif_path"]), bbox,
                                           polys if overlap else None, max_dim=max_dim)
        except Exception:  # noqa: BLE001
            jpeg = None
        if not jpeg:
            return {"error": "局部视图渲染失败", "bbox": _format_bbox(bbox),
                    "polygon_count": len(polys),
                    "polygons": _polygon_summary(polys, ctx["props"])}
        import base64

        n_overlap = len(polys) if overlap else 0
        # 图不进 tool 结果文本（防 base64 撑爆模型上下文/渲染混乱），暂存 ctx，由 agent
        # 编排在 tool_result 之后以独立 user 图消息注入（跨 provider 稳）。
        ctx["pending_visual"] = {
            "bbox": _format_bbox(bbox), "n_overlap": n_overlap,
            "data_url": "data:image/jpeg;base64," + base64.b64encode(jpeg).decode(),
        }
        index_note = (
            f"（{index} 指数灰阶切片，越高亮=越像{('水体' if index in ('ndwi', 'mndwi') else '植被')}）"
            if index else ""
        )
        return {
            "bbox": _format_bbox(bbox),
            "n_overlap": n_overlap,
            "index": index,
            "note": f"已生成局部放大视图{index_note}，下一条消息将附图片。请依据该图判断：是目标特征→add_vector 补齐"
                    f"/保持；误检（fraction 异常大、边界过度膨胀）→delete_vector 或 "
                    f"modify_vector 传更高 index_threshold 收紧。{_screening_note(ctx['module'])} "
                    "不要回显/猜测坐标。",
        }
