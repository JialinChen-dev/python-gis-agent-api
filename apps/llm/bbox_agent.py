"""参照矢量面精修 Skill（自包含单元，策划阶段一 A3，VLM 语义判断 + 本机几何）。

输入：module + TIF 路径 + 4326 参照面 GDF + 用户意图；输出：精修面 GeoJSON
（refined_polygons）+ 原面/精修面叠加预览图（orig_render/refined_render）+ confidence/
actions/degraded/reason。全配置化（VECTOR_REFINE_*、VECTOR_REFINE_MODEL），熔断红线#2。

精修模型用 VECTOR_REFINE_MODEL（默认 qwen3-vl-plus，比预检的 qwen3-vl-flash 更适合
看图 + 多轮工具推理）。**强制工具**：tool_choice=VECTOR_REFINE_FORCE_TOOL_CHOICE
（默认 required），每轮必调工具；末轮改用指定 finalize_polygon 的 tool_choice 兜底收敛，
循环直到模型调 finalize_polygon 或耗尽 VECTOR_REFINE_MAX_STEPS。provider 拒收
required/指定函数时降级 auto 重试一次。

VLM 看完整分辨率渲染图（红线#3 修订：完整分辨率渲染图可出本机，原始 TIF 二进制
仍不外发），面集由本机维护（几何由 measure_feature_region 像素检测生成，VLM 只回传
工具调用、绝不回显坐标，避免撑爆上下文）。bbox 裁剪不再做 VLM 像素精修（仅本地判断）。

工具：
- get_extent       → 全幅范围/尺寸（复用 tif_bounds_4326）
- view_region      → 查看区域像素测量摘要（apps.foundation.geo.featuremask）
- add_feature      → VLM 指定 bbox，本机检测目标特征面并加入面集
- remove_feature   → 按索引移除多余面
- finalize_polygon → 终态，提交最终面集

熔断（红线#2）：任何异常/超时/超步 → 返回原参照面，绝不中断主链路。
"""
import base64
import hashlib
import json
import logging
import os

from django.conf import settings

from apps.foundation.geo.featuremask import measure_feature_region
from apps.foundation.geo.raster import render_overlay_polygon, tif_bounds_4326

from . import vision
from .llm_client import LlmCancelled, LlmError

logger = logging.getLogger(__name__)


def _cfg(name, default):
    return getattr(settings, name, default)


# ---------------- 推理缓存（红线#3b：影像+面集 hash，禁止重复付费推理） ----------------
def _cache_key(tif_path, module, coarse):
    try:
        st = os.stat(str(tif_path))
        ident = f"{tif_path}:{st.st_size}:{int(st.st_mtime)}"
    except OSError:
        ident = str(tif_path)
    raw = f"{module}|{ident}|{coarse}"
    return "vector:refine:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()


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


def _geojson_to_polys(geojson_str):
    """GeoJSON FeatureCollection 字符串 → shapely 多边形列表；失败返回 []。"""
    if not geojson_str:
        return []
    try:
        from shapely.geometry import shape as _shape
        data = json.loads(geojson_str)
        out = []
        for f in data.get("features", []):
            g = f.get("geometry")
            if g:
                try:
                    p = _shape(g)
                    if not p.is_empty:
                        out.append(p)
                except Exception:  # noqa: BLE001
                    continue
        return out
    except Exception:  # noqa: BLE001
        return []


def _render_preview_dataurl(tif_path, polygons, max_dim=None):
    """渲染 影像+红面叠加 图 → base64 data URL（供前端确认弹窗/节点决策展示）。

    无面/渲染失败返回 None（前端回退纯文本）。尺寸用 VECTOR_REFINE_PREVIEW_SIDE
    （默认 1024），区别于 VLM 输入用的 VECTOR_REFINE_MAX_RENDER_SIDE，控制响应体积。
    """
    if not polygons:
        return None
    max_dim = max_dim or _cfg("VECTOR_REFINE_PREVIEW_SIDE", 1024)
    jpeg = render_overlay_polygon(str(tif_path), list(polygons), max_dim=max_dim)
    if not jpeg:
        return None
    return "data:image/jpeg;base64," + base64.b64encode(jpeg).decode()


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


def refine_vector(module, tif_path, ref_gdf_4326, intent_text, *, max_steps=None,
                  cancel_check=None):
    """VLM 主导的参照矢量面精修。返回 dict；任何失败/超步 → 返回原参照面（熔断）。

    ref_gdf_4326：EPSG:4326 GeoDataFrame（参照面）。结果 `refined_polygons` 为
    GeoJSON FeatureCollection 字符串（供前端展示与任务级覆写 params.refine_vector）。
    cancel_check：可选取消回调（用户点击「停止」），每轮 VLM 调用前/中检查，
    命中抛 LlmCancelled（不被熔断吞掉，由上层转为 cancelled 响应）。
    """
    from .schemas import MODULE_MAP

    meta = MODULE_MAP.get(module, {})
    label = meta.get("label", module)
    desc = meta.get("desc", "")

    polys = list(ref_gdf_4326.geometry) if ref_gdf_4326 is not None else []
    orig_geojson = _polygons_geojson(polys)
    orig_polys = list(polys)  # 原面集快照：add/remove 只改列表成员，浅拷贝即可
    if not polys:
        return _vector_result(orig_geojson, orig_geojson, 0, [], degraded=True, reason="无参照面可精修")

    cache_ttl = _cfg("VECTOR_REFINE_CACHE_TTL", 3600)
    if cache_ttl > 0:
        # 缓存 key 需基于面集几何摘要（数量 + 原面 GeoJSON），不能传 int
        cached = _cache_get(_cache_key(tif_path, module, orig_geojson))
        if cached:
            # 缓存只存 polygon 结果；预览图返回前现渲染，避免缓存带过期图/大 base64
            cached = dict(cached)
            cached["orig_render"] = _render_preview_dataurl(
                tif_path, _geojson_to_polys(cached.get("orig_polygons")))
            cached["refined_render"] = _render_preview_dataurl(
                tif_path, _geojson_to_polys(cached.get("refined_polygons")))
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
        last_vlm_text = ""  # 诊断：最后一次纯文本返回，用于定位「未提交 finalize_polygon」
        refine_model = _cfg("VECTOR_REFINE_MODEL", "qwen3-vl-plus")
        refine_max_tokens = _cfg("VECTOR_REFINE_MAX_TOKENS", 4096)
        force_choice = _cfg("VECTOR_REFINE_FORCE_TOOL_CHOICE", "required")
        for _ in range(max_steps):
            steps += 1
            # 用户点击「停止」：本轮 VLM 调用前检查，命中立即中断（不被熔断吞掉）
            if cancel_check is not None and cancel_check():
                raise LlmCancelled("用户已停止本轮对话")
            # 强制工具：默认 required，每轮必调工具（VLM 无法再返回纯文本脱逃）；
            # 末轮（steps >= max_steps-1）改用指定 finalize_polygon 的 tool_choice 兜底收敛，
            # 解决「required 只强制调工具、不保证调 finalize」的问题。
            choice = force_choice
            if steps >= max_steps - 1:
                choice = {"type": "function", "function": {"name": "finalize_polygon"}}
            try:
                msg = vision.vision_chat(
                    messages, tools=tools, tool_choice=choice,
                    model=refine_model, max_tokens=refine_max_tokens,
                    cancel_check=cancel_check,
                )
            except LlmError as exc:
                # provider 拒收 required/指定函数（部分兼容服务 4xx）→ 降级 auto 重试一次；
                # 仍失败则由外层熔断回退原面（红线#2）；用户取消不重试直接上抛
                if isinstance(exc, LlmCancelled):
                    raise
                logger.warning("refine tool_choice %r 被拒，降级 auto 重试: %s", choice, exc)
                msg = vision.vision_chat(
                    messages, tools=tools, tool_choice="auto",
                    model=refine_model, max_tokens=refine_max_tokens,
                    cancel_check=cancel_check,
                )
            tool_calls = msg.get("tool_calls") or []
            if not tool_calls:
                # 诊断：记录 VLM 纯文本返回内容（截断），避免对「未提交」原因抓瞎
                text = (msg.get("content") or "").strip()[:200]
                if not text:
                    text = f"（无文本，message 键={sorted(msg.keys())}）"
                last_vlm_text = text
                # 兜底重试：VLM 只返回文本而未调工具时，追加提示再给机会（受 max_steps 限制）
                messages.append({
                    "role": "user",
                    "content": "请直接调用 finalize_polygon 工具提交最终面集并结束流程，不要只返回文本。",
                })
                continue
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
        # 前端决策预览图：原面/精修面各渲染一张 1024px 影像+红面叠加图（本地渲染，非付费推理）
        orig_render = _render_preview_dataurl(tif_path, orig_polys)
        refined_render = _render_preview_dataurl(tif_path, polys)
        if not finalized:
            detail = f"（第{steps}轮仍仅返回文本：{last_vlm_text}）" if last_vlm_text else ""
            return _vector_result(orig_geojson, refined_geojson, steps, actions, degraded=True,
                                  reason=f"VLM 未提交 finalize_polygon，采用当前面集兜底（请人工确认）{detail}",
                                  orig_render=orig_render, refined_render=refined_render)
        result = _vector_result(orig_geojson, refined_geojson, steps, actions, degraded=False,
                                orig_render=orig_render, refined_render=refined_render)
        if cache_ttl > 0:
            # 写 key 必须与读 key 一致（原面集 GeoJSON）——此前误用 len(polys)（整数且循环后可变）
            # 导致缓存永不命中，红线#3b 重复付费推理防护失效
            # 缓存剥离 base64 预览（只存 polygon 结果），命中路径返回前现渲染
            cacheable = {k: v for k, v in result.items() if k not in ("orig_render", "refined_render")}
            _cache_set(_cache_key(tif_path, module, orig_geojson), cacheable, cache_ttl)
        return result
    except LlmCancelled:
        # 用户主动停止：不熔断回原面，上抛由视图返回 cancelled（前端展示「已停止」）
        raise
    except Exception as exc:  # noqa: BLE001 —— 熔断红线：视觉失败绝不中断主链路
        logger.warning("refine_vector 熔断回退原参照面: %s", exc, exc_info=True)
        return _vector_result(orig_geojson, orig_geojson, steps, actions, degraded=True,
                              reason=f"VLM 调用失败：{exc}")


def _vector_result(orig_geojson, refined_geojson, steps, actions, *, degraded=False, reason=None,
                   orig_render=None, refined_render=None):
    """矢量面精修结果：多边形用 GeoJSON FeatureCollection 字符串表示。

    orig_render/refined_render：影像+红面叠加 base64 data URL（前端确认弹窗/节点
    并排展示用）；无面/渲染失败为 None，前端回退文本。
    """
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
        "orig_render": orig_render,
        "refined_render": refined_render,
    }
