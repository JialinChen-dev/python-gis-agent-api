"""bbox 精细修正 Agent（策划阶段一 A3，VLM 主导）。

以视觉 VLM（qwen3-vl-flash）为底层，通过 Function Calling 工具循环把粗 bbox 收紧到
模块目标特征（水体/植被等）所在区域。VLM 看全分辨率渲染图（红线#3 修订：完整分辨率
渲染图可出本机，原始 TIF 二进制仍不外发），按需调用工具测量/复核，认定没问题后
finalize_bbox 输出精细 bbox 传给算法。

工具：
- get_extent       → 全幅范围/尺寸（复用 tif_bounds_4326）
- view_region      → 查看区域（v1 返回像素测量摘要；图像回灌为后续增强，规避
                      多模态 tool 消息在兼容 API 上的不确定性）
- measure_feature  → 按模块指数的本机像素复核（apps.core.featuremask）
- finalize_bbox    → 终态，输出精细 bbox

熔断（红线#2）：任何异常/超时/超步 → 返回原始 coarse_bbox，绝不中断主链路。
"""
import base64
import hashlib
import json
import logging
import os

from django.conf import settings

from apps.core.featuremask import measure_feature_region
from apps.core.raster import render_overlay, render_overlay_polygon, tif_bounds_4326

from . import vision

logger = logging.getLogger(__name__)


def _cfg(name, default):
    return getattr(settings, name, default)


# ---------------- 推理缓存（红线#3b：影像+bbox hash，禁止重复付费推理） ----------------
def _cache_key(tif_path, module, coarse):
    try:
        st = os.stat(str(tif_path))
        ident = f"{tif_path}:{st.st_size}:{int(st.st_mtime)}"
    except OSError:
        ident = str(tif_path)
    raw = f"{module}|{ident}|{coarse}"
    return "bbox:refine:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _cache_get(key):
    try:
        import redis as redis_lib

        r = redis_lib.Redis.from_url(
            settings.CELERY_BROKER_URL, protocol=2,
            socket_connect_timeout=1, socket_timeout=1, health_check_interval=0,
        )
        try:
            raw = r.get(key)
            return json.loads(raw) if raw else None
        finally:
            r.close()
    except Exception:  # noqa: BLE001 —— 缓存失败不阻断精修
        return None


def _cache_set(key, value, ttl):
    try:
        import redis as redis_lib

        r = redis_lib.Redis.from_url(
            settings.CELERY_BROKER_URL, protocol=2,
            socket_connect_timeout=1, socket_timeout=1, health_check_interval=0,
        )
        try:
            r.setex(key, ttl, json.dumps(value, ensure_ascii=False))
        finally:
            r.close()
    except Exception:  # noqa: BLE001
        pass


# ---------------- 工具定义 ----------------
def _tool(name, description, properties=None, required=()):
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": properties or {},
                "required": list(required),
            },
        },
    }


def _tools():
    return [
        _tool("get_extent", "获取影像全幅范围（EPSG:4326）与像素尺寸"),
        _tool(
            "view_region",
            "查看指定 bbox 区域的放大视图摘要（含目标特征像素测量，用于确认边界位置）",
            {"bbox": {"type": "string", "description": "minlon,minlat,maxlon,maxlat（EPSG:4326）"}},
            required=("bbox",),
        ),
        _tool(
            "measure_feature",
            "对指定 bbox 内目标特征做像素级测量，返回特征外接框/占比/置信度（复核用）",
            {"bbox": {"type": "string", "description": "minlon,minlat,maxlon,maxlat（EPSG:4326）"}},
            required=("bbox",),
        ),
        _tool(
            "finalize_bbox",
            "提交最终精修的 bbox，结束修正流程",
            {
                "bbox": {"type": "string", "description": "minlon,minlat,maxlon,maxlat（EPSG:4326）"},
                "note": {"type": "string", "description": "修正说明（可选）"},
            },
            required=("bbox",),
        ),
    ]


def _assistant(tc):
    return {"role": "assistant", "content": None, "tool_calls": [tc]}


def _tool_result(tc, content):
    return {"role": "tool", "tool_call_id": tc.get("id", ""), "content": content}


# ---------------- bbox 工具 ---------------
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


def _run_get_extent(tif_path):
    import rasterio

    bbox = tif_bounds_4326(str(tif_path))
    dims = {}
    try:
        with rasterio.open(tif_path) as ds:
            dims = {"width": ds.width, "height": ds.height}
    except Exception:  # noqa: BLE001
        pass
    return {"bbox_4326": bbox, **dims}


def _run_measure_feature(tif_path, module, args):
    bbox = _normalize_bbox(args.get("bbox"))
    if bbox is None:
        return {"error": "bbox 非法"}
    out = _measure_summary(tif_path, module, bbox)
    out["bbox"] = _format_bbox(bbox)
    return out


def _run_view_region(tif_path, module, args):
    bbox = _normalize_bbox(args.get("bbox"))
    if bbox is None:
        return {"error": "bbox 非法"}
    out = _measure_summary(tif_path, module, bbox)
    out["bbox"] = _format_bbox(bbox)
    out["note"] = "区域摘要已返回；图像回灌为后续增强，当前为像素测量结果"
    return out


def _measure_summary(tif_path, module, bbox):
    """measure_feature_region 的轻量摘要：只保留 VLM 需要的字段，丢弃完整 polygon 几何。

    完整 polygon_geojson 坐标数组可能数千行，回灌 tool 结果会撑爆 VLM 上下文
    （实测超 260096 token 输入上限）；v2 特征掩膜从 measure_feature_region 直接取完整结果。
    """
    out = measure_feature_region(str(tif_path), bbox, module)
    keys = ("ok", "degraded", "index", "feature", "feature_bbox_4326", "feature_fraction",
            "confidence", "reason", "stats")
    return {k: out[k] for k in keys if k in out}


# ---------------- 提示词 ----------------
def _system_prompt(label, desc):
    return (
        "你是遥感影像 bbox 精修专家。给定影像与一个粗略 bbox，通过工具核对目标特征【%s】"
        "是否被准确包围，判断原框需要扩大、收缩还是保持不变，并输出最终 bbox。\n"
        "目标特征：%s。\n"
        "必须按以下顺序核对：\n"
        "1. 调用 measure_feature（或 view_region）获取目标特征像素级外接框 feature_bbox_4326 与占比；\n"
        "2. 若目标特征延伸出原框（漏标/漏加）→ 扩大 bbox 以完整包含；\n"
        "3. 若原框包含大量非目标区域（误识别/无关区域，如陆地、岛屿、云）→ 收缩 bbox；\n"
        "4. 仅当特征外接框与原框基本一致时保持原框，并说明判断依据；\n"
        "5. bbox 均为 EPSG:4326，格式 minlon,minlat,maxlon,maxlat（逗号分隔浮点，如 119.9,31.0,120.2,31.3）。\n"
        "6. 完成核对后**必须**调用 finalize_bbox 提交最终 bbox 并结束，禁止只返回测量结果或再次测量；"
        "不要无依据扩大，也不要忽略测量结果。"
    ) % (label, desc)


def _user_prompt(label, coarse_str, intent_text):
    return (
        "用户需求：%s\n"
        "当前粗略 bbox：%s（EPSG:4326）\n"
        "请精修 bbox，使其精确包围目标特征【%s】。\n"
        "完成核对后必须调用 finalize_bbox 提交最终 bbox，不要只返回测量结果。"
    ) % (intent_text or "（未提供）", coarse_str, label)


# ---------------- 主编排 ----------------
def refine_bbox(module, tif_path, coarse_bbox, intent_text, *, max_steps=None):
    """VLM 主导的 bbox 精修。返回 dict；任何失败/超步都返回 coarse_bbox（熔断）。

    coarse_bbox 可为字符串或 [float x4]；结果 bbox 统一为字符串
    "minlon,minlat,maxlon,maxlat"（与 parse 的 params 格式一致）。
    """
    from .schemas import MODULE_MAP

    meta = MODULE_MAP.get(module, {})
    label = meta.get("label", module)
    desc = meta.get("desc", "")
    coarse = _normalize_bbox(coarse_bbox)
    if coarse is None:
        return _result(coarse_bbox, coarse_bbox, 0, [], degraded=True, reason="粗 bbox 非法")

    # 红线#3b：同一影像+bbox 命中缓存直接复用，避免重复付费推理
    cache_ttl = _cfg("BBOX_REFINE_CACHE_TTL", 3600)
    if cache_ttl > 0:
        cached = _cache_get(_cache_key(tif_path, module, coarse))
        if cached:
            return cached

    max_steps = max_steps or _cfg("BBOX_REFINE_MAX_STEPS", 4)
    steps = 0
    actions = []
    try:
        thumb = render_overlay(str(tif_path), coarse, max_dim=_cfg("BBOX_REFINE_MAX_RENDER_SIDE", 2048))
        if not thumb:
            return _result(coarse, coarse, 0, actions, degraded=True, reason="渲染初始视图失败")

        messages = [
            {"role": "system", "content": _system_prompt(label, desc)},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": _user_prompt(label, _format_bbox(coarse), intent_text)},
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:image/jpeg;base64,{base64.b64encode(thumb).decode()}"},
                    },
                ],
            },
        ]
        tools = _tools()
        final = None
        for _ in range(max_steps):
            steps += 1
            msg = vision.vision_chat(messages, tools=tools)
            tool_calls = msg.get("tool_calls") or []
            if not tool_calls:
                break  # 模型无工具调用（直接文本）→ 未收敛，回退粗框
            for tc in tool_calls:
                fn = tc.get("function") or {}
                name = fn.get("name") or ""
                try:
                    args = json.loads(fn.get("arguments") or "{}")
                except json.JSONDecodeError:
                    args = {}
                if name == "get_extent":
                    out = _run_get_extent(tif_path)
                elif name == "view_region":
                    out = _run_view_region(tif_path, module, args)
                elif name == "measure_feature":
                    out = _run_measure_feature(tif_path, module, args)
                elif name == "finalize_bbox":
                    fb = _normalize_bbox(args.get("bbox"))
                    messages.append(_assistant(tc))
                    messages.append(_tool_result(tc, json.dumps({"ok": bool(fb)}, ensure_ascii=False)))
                    actions.append(
                        {"action": "finalize_bbox", "bbox": _format_bbox(fb) if fb else None, "note": args.get("note")}
                    )
                    if fb:
                        final = fb
                    break
                else:
                    out = {"error": f"未知工具 {name}"}
                actions.append({"action": name, "args": args, "result": out})
                messages.append(_assistant(tc))
                messages.append(_tool_result(tc, json.dumps(out, ensure_ascii=False)))
            if final is not None:
                break

        if final is None:
            # VLM 未提交 finalize（超步/未收敛）：若最后一次测量已给出高置信度特征外接框，
            # 用它作为精修结果兜底（仍标记 degraded，交由前端展示让用户确认），绝不静默回粗框。
            feature = _last_feature_bbox(actions)
            if feature is not None:
                return _result(coarse, feature, steps, actions, degraded=True,
                               reason="VLM 未提交 finalize_bbox，采用像素测量特征框兜底（请人工确认）")
            return _result(coarse, coarse, steps, actions, degraded=True, reason="未收敛到 finalize_bbox")
        result = _result(coarse, final, steps, actions, degraded=False)
        if cache_ttl > 0:
            _cache_set(_cache_key(tif_path, module, coarse), result, cache_ttl)
        return result
    except Exception as exc:  # noqa: BLE001 —— 熔断红线：视觉失败绝不中断主链路
        logger.warning("refine_bbox 熔断回退粗框: %s", exc, exc_info=True)
        return _result(coarse, coarse, steps, actions, degraded=True, reason=f"VLM 调用失败：{exc}")


def _last_feature_bbox(actions):
    """从 actions 中取最后一次 measure_feature/view_region 的 feature_bbox_4326（列表→字符串）。

    用于 VLM 未 finalize 时的特征框兜底；无有效测量返回 None。
    """
    for a in reversed(actions or []):
        res = a.get("result") or {}
        if a.get("action") in ("measure_feature", "view_region") and res.get("feature_bbox_4326"):
            bbox = _normalize_bbox(res["feature_bbox_4326"])
            if bbox is not None:
                return _format_bbox(bbox)
    return None


def _safe_format(v):
    """bbox 浮点列表 → 字符串；非法值（如非法粗框）原样 str 返回，不抛错。"""
    try:
        return _format_bbox(v)
    except (TypeError, ValueError):
        return str(v)


def _result(orig, refined, steps, actions, *, degraded=False, reason=None):
    confidence = "low" if degraded else "medium"
    if not degraded:
        for a in actions:
            res = a.get("result") or {}
            if a.get("action") == "measure_feature" and isinstance(res.get("confidence"), (int, float)):
                if res["confidence"] >= 0.8:
                    confidence = "high"
                    break
    return {
        "orig_bbox": _safe_format(orig),
        "refined_bbox": _safe_format(refined),
        "confidence": confidence,
        "steps": steps,
        "actions": actions,
        "degraded": degraded,
        "reason": reason,
    }


# ---------------- 矢量面精修 Agent（VLM 语义判断 + 本机几何） ----------------
# 核心约束：面几何数千坐标，整段塞 VLM tool 消息会撑爆 260096 token 上限。
# 因此面集由本机维护（shapely 多边形列表），VLM 只看影像 + 面叠加渲染图 + 面集摘要，
# 通过语义工具（add_feature/remove_feature/finalize_polygon）做增删决策，
# 几何由本机 measure_feature_region 像素检测生成，VLM 永不回显坐标。

def _polygons_geojson(polys):
    """shapely 多边形列表 → GeoJSON FeatureCollection 字符串（供结果与覆写）。"""
    import json as _json

    try:
        from shapely.geometry import mapping
    except Exception:  # noqa: BLE001
        return "{}"
    feats = []
    for p in list(polys) if polys is not None else []:
        if p is None or p.is_empty:
            continue
        try:
            feats.append({"type": "Feature", "geometry": mapping(p), "properties": {}})
        except Exception:  # noqa: BLE001
            continue
    return _json.dumps({"type": "FeatureCollection", "features": feats}, ensure_ascii=False)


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


def _vector_tools():
    return [
        _tool("get_extent", "获取影像全幅范围（EPSG:4326）与像素尺寸"),
        _tool(
            "view_region",
            "查看指定 bbox 区域的像素测量摘要（目标特征外接框/占比），用于确认该处是否属于目标特征",
            {"bbox": {"type": "string", "description": "minlon,minlat,maxlon,maxlat（EPSG:4326）"}},
            required=("bbox",),
        ),
        _tool(
            "add_feature",
            "在指定 bbox 区域检测目标特征面并加入参照面集（用于补齐漏加的水体/植被等面）",
            {"bbox": {"type": "string", "description": "minlon,minlat,maxlon,maxlat（EPSG:4326）"}},
            required=("bbox",),
        ),
        _tool(
            "remove_feature",
            "按索引移除参照面集中的多余面（误识别/无关区域）",
            {"index": {"type": "integer", "description": "面集索引（从 0 开始，见面集摘要）"}},
            required=("index",),
        ),
        _tool(
            "finalize_polygon",
            "确认当前参照面集无漏加/多余，提交最终面集并结束修正流程",
            {"note": {"type": "string", "description": "修正说明（可选）"}},
        ),
    ]


def _vector_system_prompt(label, desc):
    return (
        "你是遥感影像参照矢量面精修专家。给定影像与一组参照面（目标特征【%s】的矢量面），"
        "你的任务是判断参照面是否有**漏加**（实际存在但未标的目标特征面）或**多余**"
        "（误识别/无关区域被标为面），并通过工具增删，使面集精确贴合目标特征。\n"
        "目标特征：%s。\n"
        "必须按以下顺序核对：\n"
        "1. 先看影像与参照面叠加图（红面为参照面），对照目标特征逐块检查；\n"
        "2. 若某处影像有明显目标特征但参照面缺失 → 调用 add_feature 传入该处 bbox，本机会检测并加入；\n"
        "3. 若某参照面覆盖的是非目标区域（陆地/岛屿/云/无关地物）→ 调用 remove_feature 按索引移除；\n"
        "4. 可用 view_region 复核某处是否确属目标特征；面集摘要会随每个工具结果返回；\n"
        "5. bbox 均为 EPSG:4326，格式 minlon,minlat,maxlon,maxlat（逗号分隔浮点，如 119.9,31.0,120.2,31.3）。\n"
        "6. 全部核对完成后**必须**调用 finalize_polygon 提交最终面集并结束，禁止只返回文本。"
    ) % (label, desc)


def _vector_user_prompt(label, intent_text, n_polys):
    return (
        "用户需求：%s\n"
        "当前参照面集包含 %d 个面（见叠加图红面；面集摘要随工具结果返回）。\n"
        "请核对是否漏加或多余，用 add_feature/remove_feature 调整，完成后调用 finalize_polygon。"
    ) % (intent_text or "（未提供）", n_polys)


def _run_add_feature(tif_path, module, polys, args):
    """VLM 指定 bbox → 本机 measure_feature_region 检测特征面 → 加入面集。"""
    bbox = _normalize_bbox(args.get("bbox"))
    if bbox is None:
        return {"error": "bbox 非法", "polygon_count": len(polys), "polygons": _polygon_summary(polys)}
    out = _measure_summary(tif_path, module, bbox)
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


def _run_remove_feature(polys, args):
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


def refine_vector(module, tif_path, ref_gdf_4326, intent_text, *, max_steps=None):
    """VLM 主导的参照矢量面精修。返回 dict；任何失败/超步 → 返回原参照面（熔断）。

    ref_gdf_4326：EPSG:4326 GeoDataFrame（参照面）。结果 `refined_polygons` 为
    GeoJSON FeatureCollection 字符串（供前端展示与任务级覆写 params.refine_vector）。
    """
    from .schemas import MODULE_MAP

    meta = MODULE_MAP.get(module, {})
    label = meta.get("label", module)
    desc = meta.get("desc", "")

    polys = list(ref_gdf_4326.geometry) if ref_gdf_4326 is not None else []
    orig_geojson = _polygons_geojson(polys)
    if not polys:
        return _vector_result(orig_geojson, orig_geojson, 0, [], degraded=True, reason="无参照面可精修")

    cache_ttl = _cfg("VECTOR_REFINE_CACHE_TTL", 3600)
    if cache_ttl > 0:
        # 缓存 key 需基于面集几何摘要（数量 + 原面 GeoJSON），不能传 int
        cached = _cache_get(_cache_key(tif_path, module, _polygons_geojson(polys)))
        if cached:
            return cached

    max_steps = max_steps or _cfg("VECTOR_REFINE_MAX_STEPS", 4)
    steps = 0
    actions = []
    try:
        thumb = render_overlay_polygon(
            str(tif_path), polys, max_dim=_cfg("VECTOR_REFINE_MAX_RENDER_SIDE", 2048)
        )
        if not thumb:
            return _vector_result(orig_geojson, orig_geojson, 0, actions, degraded=True,
                                  reason="渲染初始视图失败")

        messages = [
            {"role": "system", "content": _vector_system_prompt(label, desc)},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": _vector_user_prompt(label, intent_text, len(polys))},
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:image/jpeg;base64,{base64.b64encode(thumb).decode()}"},
                    },
                ],
            },
        ]
        tools = _vector_tools()
        finalized = False
        for _ in range(max_steps):
            steps += 1
            msg = vision.vision_chat(messages, tools=tools)
            tool_calls = msg.get("tool_calls") or []
            if not tool_calls:
                break  # 无工具调用 → 未收敛，回退原参照面
            for tc in tool_calls:
                fn = tc.get("function") or {}
                name = fn.get("name") or ""
                try:
                    args = json.loads(fn.get("arguments") or "{}")
                except json.JSONDecodeError:
                    args = {}
                if name == "get_extent":
                    out = _run_get_extent(tif_path)
                elif name == "view_region":
                    out = _run_view_region(tif_path, module, args)
                elif name == "add_feature":
                    out = _run_add_feature(tif_path, module, polys, args)
                elif name == "remove_feature":
                    out = _run_remove_feature(polys, args)
                elif name == "finalize_polygon":
                    actions.append({"action": "finalize_polygon", "note": args.get("note"),
                                    "polygon_count": len(polys)})
                    messages.append(_assistant(tc))
                    messages.append(_tool_result(tc, json.dumps({"ok": True}, ensure_ascii=False)))
                    finalized = True
                    break
                else:
                    out = {"error": f"未知工具 {name}"}
                actions.append({"action": name, "args": args, "result": out})
                messages.append(_assistant(tc))
                messages.append(_tool_result(tc, json.dumps(out, ensure_ascii=False)))
            if finalized:
                break

        refined_geojson = _polygons_geojson(polys)
        if not finalized:
            return _vector_result(orig_geojson, refined_geojson, steps, actions, degraded=True,
                                  reason="VLM 未提交 finalize_polygon，采用当前面集兜底（请人工确认）")
        result = _vector_result(orig_geojson, refined_geojson, steps, actions, degraded=False)
        if cache_ttl > 0:
            _cache_set(_cache_key(tif_path, module, len(polys)), result, cache_ttl)
        return result
    except Exception as exc:  # noqa: BLE001 —— 熔断红线：视觉失败绝不中断主链路
        logger.warning("refine_vector 熔断回退原参照面: %s", exc, exc_info=True)
        return _vector_result(orig_geojson, orig_geojson, steps, actions, degraded=True,
                              reason=f"VLM 调用失败：{exc}")


def _vector_result(orig_geojson, refined_geojson, steps, actions, *, degraded=False, reason=None):
    """矢量面精修结果：多边形用 GeoJSON FeatureCollection 字符串表示。"""
    confidence = "low" if degraded else "medium"
    if not degraded:
        for a in actions:
            res = a.get("result") or {}
            if a.get("action") in ("add_feature", "view_region") and isinstance(res.get("confidence"), (int, float)):
                if res["confidence"] >= 0.8:
                    confidence = "high"
                    break
    return {
        "orig_polygons": orig_geojson,
        "refined_polygons": refined_geojson,
        "confidence": confidence,
        "steps": steps,
        "actions": actions,
        "degraded": degraded,
        "reason": reason,
    }
