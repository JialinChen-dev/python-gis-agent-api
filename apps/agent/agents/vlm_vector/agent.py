"""VLM 第一原则主观勾画 Skill（vlm_vector agent，自包含单元，策划阶段一 A3）。

输入：module + TIF 路径 + 用户意图（ref_gdf_4326 参照面**仅保留参数、不作为勾画起点**）；
输出：勾画面 GeoJSON（refined_polygons）+ 影像/勾画面叠加预览图（orig_render/refined_render）+
confidence/actions/degraded/reason。全配置化（VECTOR_REFINE_*、OUTLINE_*），熔断红线#2。

勾画意图（用户需求 Q1）：**不依赖原始矢量面**——VLM 基于影像做第一原则主观判断，
调用 scan_features/add_vector 从零勾画目标区域，delete/modify 修整自勾画面，finalize 提交。
PostGIS 既有参照面不再作为「需保留/修正」的参照进提示词或初始叠画。

精修模型用 VECTOR_REFINE_MODEL（默认 qwen3-vl-plus，比预检的 qwen3-vl-flash 更适合
看图 + 多轮工具推理）。**强制工具**：tool_choice=VECTOR_REFINE_FORCE_TOOL_CHOICE
（默认 required），每轮必调工具；末轮改用指定 finalize_polygon 的 tool_choice 兜底收敛，
循环直到模型调 finalize_polygon 或耗尽 VECTOR_REFINE_MAX_STEPS。provider 拒收
required/指定函数时降级 auto 重试一次（chat_func 钩子内实现）。

VLM 看完整分辨率渲染图（红线#3 修订：完整分辨率渲染图可出本机，原始 TIF 二进制
仍不外发），面集由本机维护（几何由 measure_feature_region 像素检测生成，VLM 只回传
工具调用、绝不回显坐标，避免撑爆上下文）。bbox 裁剪不再做 VLM 像素精修（仅本地判断）。

熔断（红线#2）：任何异常/超时/超步 → 返回原参照面，绝不中断主链路；
用户取消的 LlmCancelled 不被熔断吞掉（基类 run_tool_loop 模式）。

工具执行实现随工具文件（`tools/vector_tools.py`），本文件只做编排。
"""
import base64
import hashlib
import json
import logging
import os
import re

from django.conf import settings

from apps.foundation.geo.raster import render_overlay_polygon

from .. import get_agent
from ...models import Conversation, ConversationMessage
from ...util import vision
from ...util.context import estimate_tokens
from ...util.llm_client import LlmCancelled, LlmError
from ..base import BaseAgent
from .prompts import _vector_system_prompt, _vector_user_prompt

logger = logging.getLogger(__name__)

_AGENT = "vlm_vector"


def _cfg(name, default):
    return getattr(settings, name, default)


def _coerce_text_tool_calls(msg):
    """思考版 VL 模型兼容：把 content 里的文本工具意图还原成结构化 tool_calls。

    部分 thinking 模型（如 qwen3-vl-235b-a22b-thinking）在非流式+工具循环下不落
    结构化 tool_calls，而是把 `[{"tool": name, "arguments": {...}}]` 以纯文本输出在
    content（enable_thinking=false 对思考版不生效）。这里解析该形态并合成 tool_calls，
    保证循环对任何模型都可用；已是 tool_calls 或解析失败时原样返回。
    """
    if msg.get("tool_calls") or not isinstance(msg.get("content"), str):
        return msg
    text = msg["content"].strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
        text = re.sub(r"\s*```\s*$", "", text)
    if not (text.startswith("[") or text.startswith("{")):
        return msg
    try:
        arr = json.loads(text)
    except json.JSONDecodeError:
        return msg
    if isinstance(arr, dict):
        arr = [arr]
    if not (isinstance(arr, list) and arr and all(isinstance(x, dict) and x.get("tool") for x in arr)):
        return msg
    logger.warning("VLM 工具调用以文本形式返回（思考版模型），已解析还原 %d 个工具意图", len(arr))
    msg = dict(msg)
    msg["content"] = ""
    msg["tool_calls"] = [
        {
            "id": f"call_text_{i}",
            "type": "function",
            "function": {
                "name": str(x["tool"]),
                "arguments": json.dumps(x.get("arguments") or {}, ensure_ascii=False),
            },
        }
        for i, x in enumerate(arr)
    ]
    return msg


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


# ---------------- 几何 / 渲染 ----------------
def _polygons_geojson(polys, props=None):
    """shapely 多边形列表（+ 平行属性列表）→ GeoJSON FeatureCollection 字符串（供结果与覆写）。"""
    import json as _json

    try:
        from shapely.geometry import mapping
    except Exception:  # noqa: BLE001
        return "{}"
    props = props or []
    feats = []
    for i, p in enumerate(list(polys) if polys is not None else []):
        if p is None or p.is_empty:
            continue
        try:
            feats.append({
                "type": "Feature", "geometry": mapping(p),
                "properties": props[i] if i < len(props) and props[i] else {},
            })
        except Exception:  # noqa: BLE001
            continue
    return _json.dumps({"type": "FeatureCollection", "features": feats}, ensure_ascii=False)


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
            if a.get("action") in ("add_vector", "view_region") and isinstance(res.get("confidence"), (int, float)):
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


# ---------------- 矢量面精修 Agent ----------------
class VlmVectorAgent(BaseAgent):
    name = "vlm_vector"
    description = "VLM 参照矢量面精修"
    tool_names = ("get_extent", "view_region", "visualize_polygon", "scan_features",
                  "add_vector", "delete_vector", "modify_vector", "finalize_polygon")

    @property
    def model(self):
        return getattr(settings, "VECTOR_REFINE_MODEL", "qwen3-vl-plus")

    def run(self, *, module, tif_path, ref_gdf_4326, intent_text, outline_instruction=None,
            max_steps=None, cancel_check=None, confirm_handler=None, judge_retries_left=None,
            progress_callback=None):
        """VLM 主导的**第一原则主观勾画**（不再以原始矢量面为参照）。返回 dict；失败 → 降级返回。

        ref_gdf_4326：EPSG:4326 GeoDataFrame（PostGIS 参照面，**仅作保留参数、不计入勾画起点**）。
        结果 `refined_polygons` 为 GeoJSON FeatureCollection 字符串（供前端展示与任务级覆写
        params.refine_vector）。VLM 直接基于影像做第一原则主观判断，调用 scan_features/add_vector
        勾画目标区域（面集从零开始）、delete/modify 修整自勾画面，finalize 提交；未产出任何区域
        → 降级"从零勾画失败"（不阻断主链路）。
        cancel_check：可选取消回调（用户点击「停止」），每轮 VLM 调用前/中检查，
        命中抛 LlmCancelled（不被熔断吞掉，由上层转为 cancelled 响应）。
        confirm_handler（plan §8.4）：可选回调 `(question, options) -> {ok, feedback}`，
        当 VLM 调 request_user_confirm 工具时挂起等用户答复，答复回灌后继续循环。
        """
        # MODULE_MAP 为模块目录域数据（label/desc 供提示词），经 llm_param.schemas 复用；
        # 延迟 import 避免与 llm_param 装配时序耦合（agent 间协作经注册表，数据可共享）
        from ..llm_param.schemas import MODULE_MAP

        meta = MODULE_MAP.get(module, {})
        label = meta.get("label", module)
        desc = meta.get("desc", "")
        phase_type = "dual" if meta.get("min_files", 1) >= 2 else "single"

        # 用户需求（vlm 勾画意图变更，Q1）：**不再以原始矢量面作为参照** —— VLM 直接基于
        # 影像做第一原则主观判断，调用 scan_features/add_vector 勾画目标区域，忽略传入的
        # `ref_gdf_4326` 参照面（PostGIS 既有矢量仅作下游 refine_vector 候选，不作为勾画起点
        # 或「需保留/修正」的参照）。故 poly 面集一律从零开始，提示词亦按空面集从零勾画引导。
        props = []
        polys = []
        orig_geojson = _polygons_geojson(polys, props)
        orig_polys = list(polys)  # 原面集快照：add/remove 只改列表成员，浅拷贝即可
        from_scratch = True

        cache_ttl = _cfg("VECTOR_REFINE_CACHE_TTL", 3600)
        if cache_ttl > 0:
            # 勾画意图改变后（Q1 第一原则主观勾画）原面目为恒空，缓存区分度丢失，
            # 故把 outline_instruction + intent_text 一并纳入 key，避免同一影像/模块下
            # 不同勾画意图（如「只勾主渠」vs「勾全部水体」）误命中陈旧缓存。
            coarse = f"{orig_geojson}|{outline_instruction or ''}|{intent_text or ''}"
            cached = _cache_get(_cache_key(tif_path, module, coarse))
            if cached:
                # 缓存命中：同为一次有效勾画结果，也须走进度回调发一帧最终快照，
                # 否则执行阶段重跑即时返回、前端 LIVE 恒「等待勾画事件」（看不到动画）。
                # 回调异常绝不放大（与 _emit_progress 同一熔断语义）。
                try:
                    if progress_callback:
                        progress_callback({
                            "action": "finalize_polygon",
                            "args": {},
                            "geojson": cached.get("refined_polygons"),
                            "bbox": None,
                            "cached": True,
                        })
                except Exception:  # noqa: BLE001
                    logger.warning("缓存命中进度回调异常（已忽略）", exc_info=True)
                # 缓存只存 polygon 结果；预览图返回前现渲染，避免缓存带过期图/大 base64
                cached = dict(cached)
                cached["orig_render"] = _render_preview_dataurl(
                    tif_path, _geojson_to_polys(cached.get("orig_polygons")))
                cached["refined_render"] = _render_preview_dataurl(
                    tif_path, _geojson_to_polys(cached.get("refined_polygons")))
                return cached

        max_steps = max_steps or _cfg("VECTOR_REFINE_MAX_STEPS", 4)
        refine_model = _cfg("VECTOR_REFINE_MODEL", "qwen3-vl-plus")
        refine_max_tokens = _cfg("VECTOR_REFINE_MAX_TOKENS", 4096)
        force_choice = _cfg("VECTOR_REFINE_FORCE_TOOL_CHOICE", "required")
        steps = [0]  # 实际轮数（chat_func 每轮更新，供熔断路径与结果统计）
        state = {"tif_path": tif_path, "module": module, "polys": polys, "props": props,
                 "actions": [], "finalized": False}
        by_name = {t.name: t for t in self._tools}
        last_vlm_text = [""]  # 诊断：最后一次纯文本返回，用于定位「未提交 finalize_polygon」

        def _emit_progress(name, args=None, result=None):
            """工具循环逐帧快照回调（动态勾画缩略图，见 CLAUDE.md「动态矢量勾画」）。

            payload 轻量：当前面集 GeoJSON(全坐标，前端画 path)+ 涉及 bbox；不塞 base64 渲染图。
            回调异常**绝不放大**——只打日志不阻断工具循环（红线，沿用熔断语义）。
            progress_callback 缺省(parse/bbox_refine 同步路径) → 静默 no-op。
            """
            if not progress_callback:
                return
            bbox = None
            if isinstance(result, dict):
                bbox = result.get("bbox")
            if not bbox and isinstance(args, dict):
                bbox = args.get("bbox")
            try:
                progress_callback({
                    "action": name,
                    "args": dict(args or {}),
                    "geojson": _polygons_geojson(polys, props),
                    "bbox": bbox,
                })
            except Exception:  # noqa: BLE001 —— 实时回调异常不阻断工具循环
                logger.warning("vlm_vector 进度回调异常（已忽略）", exc_info=True)

        def chat_func(msgs, tools_, choice, step):
            steps[0] = step
            try:
                return _coerce_text_tool_calls(vision.vision_chat(
                    msgs, tools=tools_, tool_choice=choice,
                    model=refine_model, max_tokens=refine_max_tokens, cancel_check=cancel_check,
                ))
            except LlmError as exc:
                # provider 拒收 required/指定函数（部分兼容服务 4xx）→ 降级 auto 重试一次；
                # 仍失败则由外层熔断回退原面（红线#2）；用户取消不重试直接上抛
                if isinstance(exc, LlmCancelled):
                    raise
                logger.warning("refine tool_choice %r 被拒，降级 auto 重试: %s", choice, exc)
                return _coerce_text_tool_calls(vision.vision_chat(
                    msgs, tools=tools_, tool_choice="auto",
                    model=refine_model, max_tokens=refine_max_tokens, cancel_check=cancel_check,
                ))

        def build_tools(step):
            return [t.spec(state) for t in self._tools]

        def choose_tool_choice(step):
            # 强制工具：默认 required，每轮必调工具（VLM 无法再返回纯文本脱逃）；
            # 末轮（step >= max_steps-1）改用指定 finalize_polygon 的 tool_choice 兜底收敛，
            # 解决「required 只强制调工具、不保证调 finalize」的问题。
            if step >= max_steps - 1:
                return {"type": "function", "function": {"name": "finalize_polygon"}}
            return force_choice

        def handle_tool_calls(tool_calls, messages, step):
            for tc in tool_calls:
                fn = tc.get("function") or {}
                name = fn.get("name") or ""
                try:
                    args = json.loads(fn.get("arguments") or "{}")
                except json.JSONDecodeError:
                    args = {}
                if name == "finalize_polygon":
                    state["actions"].append({"action": "finalize_polygon", "note": args.get("note"),
                                             "polygon_count": len(polys)})
                    _emit_progress("finalize_polygon", args)
                    messages.append(self._assistant(tc))
                    messages.append(self._tool_result(tc, json.dumps({"ok": True}, ensure_ascii=False)))
                    state["finalized"] = True
                    return True
                tool = by_name.get(name)
                if tool is None:
                    result = {"error": f"未知工具 {name}"}
                elif not tool.check_model(self.model):
                    result = {"error": f"该工具仅允许模型 {tool.allowed_models} 调用"}
                else:
                    result = tool.run(args, state)
                _emit_progress(name, args, result)
                state["actions"].append({"action": name, "args": args, "result": result})
                messages.append(self._assistant(tc))
                messages.append(self._tool_result(tc, json.dumps(result, ensure_ascii=False)))
            # visualize_polygon 的局部放大图：工具把 data_url 暂存 state.pending_visual，
            # 在 tool_result 之后追加一条**独立 user 图消息**注入（tool 消息内嵌图各 provider
            # 支持不一，独立 user 消息与初始 user image_url 同源，跨 provider 稳）。
            pending = state.pop("pending_visual", None)
            if pending is not None:
                # 局部放大视图的判误检/收紧引导：模块感知（issue 2）——水体/耕地/林地等
                # 各自目标与常见误检不同，由知识卡 screening_text 生成；不再写死「河谷/山坡/水面」。
                from apps.foundation.geo.outlines import screening_text

                caption = (
                    f"这是 bbox={pending['bbox']} 的局部放大视图（overlap 当前面 "
                    f"{pending['n_overlap']} 个，红面为当前面集）。\n{screening_text(module)}"
                    "\n不要回显或猜测坐标，坐标由本机维护。"
                )
                messages.append({
                    "role": "user",
                    "content": [
                        {"type": "text", "text": caption},
                        {"type": "image_url",
                         "image_url": {"url": pending["data_url"]}},
                    ],
                })
            return False

        def on_no_tool_calls(msg, messages, step):
            # 诊断：记录 VLM 纯文本返回内容（截断），避免对「未提交」原因抓瞎
            text = (msg.get("content") or "").strip()[:200]
            if not text:
                text = f"（无文本，message 键={sorted(msg.keys())}）"
            last_vlm_text[0] = text
            # 兜底重试：VLM 只返回文本而未调工具时，追加提示再给机会（受 max_steps 限制）
            messages.append({
                "role": "user",
                "content": "请直接调用 finalize_polygon 工具提交最终面集并结束流程，不要只返回文本。",
            })
            return False

        try:
            thumb = render_overlay_polygon(
                str(tif_path), polys, max_dim=_cfg("VECTOR_REFINE_MAX_RENDER_SIDE", 2048)
            )
            if not thumb:
                return _vector_result(orig_geojson, orig_geojson, 0, state["actions"], degraded=True,
                                      reason="渲染初始视图失败")

            messages = [
                {"role": "system", "content": _vector_system_prompt(module, label, desc)},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": _vector_user_prompt(
                            module, label, intent_text, len(polys), phase_type,
                            outline_instruction=outline_instruction)},
                        {
                            "type": "image_url",
                            "image_url": {"url": f"data:image/jpeg;base64,{base64.b64encode(thumb).decode()}"},
                        },
                    ],
                },
            ]
            self.run_tool_loop(
                messages,
                chat_func=chat_func,
                build_tools=build_tools,
                handle_tool_calls=handle_tool_calls,
                on_no_tool_calls=on_no_tool_calls,
                choose_tool_choice=choose_tool_choice,
                max_steps=max_steps,
                cancel_check=cancel_check,
                confirm_handler=confirm_handler,
            )

            # 收尾拓扑净化：吞掉勾画循环 in-memory 编辑残留（自相交/碎斑/尖刺），
            # 平行属性列表 props 按保留索引同步裁剪（保持与 polys 同序）。
            if polys:
                from apps.foundation.geo.geometry_clean import purify_polys

                polys, kept_indices = purify_polys(
                    polys,
                    min_area_deg2=getattr(settings, "VECTOR_CLEAN_MIN_AREA_DEG2", 1e-9),
                    max_sliver_ratio=getattr(settings, "VECTOR_CLEAN_MAX_SLIVER_RATIO", 0.02),
                )
                if kept_indices:
                    props = [props[i] for i in sorted(kept_indices)]
                    while len(props) < len(polys):
                        props.append(None)
            refined_geojson = _polygons_geojson(polys, props)
            # 前端决策预览图：原面/精修面各渲染一张 1024px 影像+红面叠加图（本地渲染，非付费推理）
            orig_render = _render_preview_dataurl(tif_path, orig_polys)
            refined_render = _render_preview_dataurl(tif_path, polys)
            if from_scratch and not polys:
                # 从零勾画未产出任何区域：降级返回（提示人工标注/换影像），不阻断主链路。
                # 注意：此时 state["finalized"] 可能为 True（VLM 直接 finalize 提交空面集）。
                # 带上 VLM 末次文本（截断）便于定位「为什么没调工具」。
                reason = "从零勾画失败：VLM 未勾画出任何目标区域（请人工标注或更换影像）"
                if last_vlm_text[0]:
                    reason += f"；VLM末次文本：{last_vlm_text[0][:120]}"
                return _vector_result(orig_geojson, refined_geojson, steps[0], state["actions"],
                                      degraded=True,
                                      reason=reason,
                                      orig_render=orig_render, refined_render=refined_render)
            if not state["finalized"]:
                # 未显式调 finalize：视为当前面集已收敛并自动提交，不再降级、不跳过确认。
                # add/delete/modify 在循环中已实时作用于 `polys`，finalize 仅置位标志，
                # 最终 `refined_polygons` 本就是当前面集——逐轮编辑不会因未 finalize 丢失。
                # 根治「工具循环耗尽未提交 finalize → 直接降级且跳过 confirm 门」的伪故障：
                # 部分 provider 不落 tool_choice 指定函数名，末轮强制 finalize（choose_tool_choice）
                # 落空返回普通工具调用，既无 LlmError（不触发 auto 兜底）也无 finalize → finalized=False。
                # 现统一视当前面集为最终提交，交由 confirm 门让用户批准/反馈重精修，
                # 仅真正的 VLM 异常（except 熔断）与空产出（from_scratch）才降级。
                state["actions"].append({
                    "action": "finalize_polygon",
                    "note": "工具循环耗尽自动提交当前面集（VLM 未显式调用 finalize）",
                    "polygon_count": len(polys),
                })
            result = _vector_result(orig_geojson, refined_geojson, steps[0], state["actions"], degraded=False,
                                    orig_render=orig_render, refined_render=refined_render)
            # Q2 独立 VLM 合规判定 + 预算内自动带反馈重精修一次（收尾，见 _auto_judge_retry）。
            # 仅未降级且有渲染图时才判定；结果附 conformance，miss/overdraw/empty 触发一次重精修。
            judge_budget = (getattr(settings, "OUTLINE_JUDGE_MAX_RETRY", 1)
                            if judge_retries_left is None else judge_retries_left)
            if not result.get("degraded"):
                result = self._auto_judge_retry(
                    module, tif_path, result, orig_geojson, intent_text,
                    outline_instruction, cancel_check, judge_budget)
            # R2 §2.2 精修确认门：有 confirm_handler（执行循环委派路径）且未降级时，
            # Lead 带预览图询问用户精修面是否符合要求——approved 才让结果进入下行建任务。
            if confirm_handler is not None and not result.get("degraded"):
                result = self._confirm_refine(
                    module, tif_path, result, orig_geojson, polys, intent_text,
                    forward_tif_path=str(tif_path),
                    confirm_handler=confirm_handler, cancel_check=cancel_check,
                )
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
            # 熔断也渲染原面预览图（本地渲染不依赖 VLM），保证前端弹窗始终有图可对比
            orig_render = _render_preview_dataurl(tif_path, orig_polys)
            return _vector_result(orig_geojson, orig_geojson, steps[0], state["actions"], degraded=True,
                                  reason=f"VLM 调用失败：{exc}",
                                  orig_render=orig_render, refined_render=orig_render)


# ---------------- 精修确认门（R2 §2.2） ----------------
    def _confirm_refine(self, module, tif_path, result, orig_geojson, refined_polys,
                        intent_text, *, forward_tif_path, confirm_handler, cancel_check,
                        max_rounds=2):
        """精修后 Lead 带预览图询问（仅当 confirm_handler 注入时触发）。

        - ok（符合）→ 保持精修结果，进入下行建任务；
        - 带 feedback → 以当前精修面为起点、反馈追加进意图重精修（递归 self.run，
          confirm_handler=None 免内层再问），本轮再问，≤ max_rounds；
        - 明确否决且无反馈 → 回原参照面（degraded），流水线继续不中断。
        """
        def _count(fc_str):
            try:
                return len(json.loads(fc_str or "{}").get("features", []))
            except (json.JSONDecodeError, TypeError):
                return "?"

        for _round in range(max_rounds):
            n_orig = _count(result.get("orig_polygons"))
            n_ref = _count(result.get("refined_polygons"))
            question = (
                f"VLM 参照矢量面精修完成：面数 {n_orig} → {n_ref}，"
                f"置信度 {result.get('confidence', '?')}。精修后的参照面是否符合要求？"
            )
            answer = confirm_handler(
                question,
                ["符合，继续执行", "不符合，重新精修", "放弃精修，用原面"],
                content={
                    "kind": "vector_refine_confirm",
                    "orig_render": result.get("orig_render"),
                    "refined_render": result.get("refined_render"),
                    "orig_count": n_orig,
                    "refined_count": n_ref,
                    "confidence": result.get("confidence"),
                },
            )
            if answer.get("ok"):
                return result
            feedback = (answer.get("feedback") or "").strip()
            if not feedback:
                # 用户明确否决（选了重精修/放弃但无反馈文本）→ 回原参照面，继续执行不中断
                return _vector_result(
                    result.get("orig_polygons"), result.get("orig_polygons"),
                    result.get("steps"), result.get("actions"), degraded=True,
                    reason="用户否决精修，采用原参照面",
                    orig_render=result.get("orig_render"),
                    refined_render=result.get("orig_render"),
                )
            # 带反馈 → 以当前精修面为参照起点重新精修
            start_gdf = None
            try:
                from apps.foundation.geo.ref_vector import refine_vector_to_gdf
                start_gdf = refine_vector_to_gdf(
                    result.get("refined_polygons"), forward_tif_path,
                )
            except Exception:  # noqa: BLE001 —— 参照面重建失败则保持当前结果
                start_gdf = None
            if start_gdf is None or not len(start_gdf):
                return result
            result = self.run(
                module=module, tif_path=tif_path, ref_gdf_4326=start_gdf,
                intent_text=f"{intent_text}\n用户补充要求：{feedback}",
                cancel_check=cancel_check, confirm_handler=None,
                judge_retries_left=0,  # 人类反馈重精修路径不再自动判定重试
            )
        return result

    # ---------------- Q2 独立 VLM 合规判定 + 自动重精修 ----------------
    def _judge_feedback(self, judge, verdict) -> str:
        """把判定 verdict/issues 转成一条给 vlm_vector 重精修的反馈指令（中文）。"""
        issues = (judge.get("issues") or [])[:2]
        descs = "；".join(i.get("description") or "" for i in issues if i.get("description"))
        extra = f"。判定说明：{descs}" if descs else ""
        if verdict == "empty":
            return (
                f"系统自动判定：本次勾画未产出目标区域{extra}。请用 get_extent 了解整体范围，"
                "再用 scan_features（bbox 缺省全幅，必要时分块）批量检测目标候选，确能识别时"
                "勾出主要目标区域后 finalize；仍无法识别则 finalize 提交空面集。"
            )
        if verdict == "miss_target":
            return (
                f"系统自动判定漏勾/勾错目标{extra}。请补齐真正的目标区域（主体/主渠），"
                "用 scan_features 批量补检或 add_vector 按需补上；避免只勾次要支流或杂碎斑块。"
            )
        if verdict == "overdraw":
            return (
                f"系统自动判定勾画过度（把岸/阴影/非目标包入）{extra}。请用 modify_vector "
                "传更高 index_threshold（如 mndwi 收紧到 0.4）把边界收到目标边缘，"
                "或 delete_vector 删除明显误包的杂面。"
            )
        return ""

    def _auto_judge_retry(self, module, tif_path, result, orig_geojson, intent_text,
                          outline_instruction, cancel_check, retries_left):
        """对勾画面跑一次独立 VLM 合规判定，预算内 miss/overdraw/empty 自动带反馈重精修。

        视觉判据可信 → 附 `result["conformance"]`；判定不可用/图缺失 → 原样返回（走人类确认门）。
        重精修用自身 run 递归（以外层面为参照起点注入反馈），预算递减防无限循环。
        """
        if retries_left <= 0:
            return result
        render = result.get("refined_render")
        if not render:
            return result
        from apps.agent.util.outline_judge import judge_outline

        try:
            judge = judge_outline(
                module=module, intent_text=intent_text,
                outline_instruction=outline_instruction, image_url=render,
                cancel_check=cancel_check,
            )
        except Exception:  # noqa: BLE001 —— 判定异常不外溢，走人类确认门
            judge = {"verdict": None, "degraded": True}
        if judge.get("degraded") or judge.get("verdict") is None:
            return result  # 判定不可用 → 不附 conformance，维持人类确认门
        result = dict(result)
        result["conformance"] = judge
        verdict = judge.get("verdict")
        if verdict not in ("miss_target", "overdraw", "empty"):
            return result
        feedback = self._judge_feedback(judge, verdict)
        if not feedback:
            return result
        start_gdf = None
        try:
            from apps.foundation.geo.ref_vector import refine_vector_to_gdf

            start_gdf = refine_vector_to_gdf(result.get("refined_polygons"), str(tif_path))
        except Exception:  # noqa: BLE001 —— 参照面重建失败则保持当前结果
            start_gdf = None
        if start_gdf is None or not len(start_gdf):
            return result
        return self.run(
            module=module, tif_path=tif_path, ref_gdf_4326=start_gdf,
            intent_text=f"{intent_text}\n系统判定反馈：{feedback}",
            outline_instruction=outline_instruction,
            cancel_check=cancel_check, confirm_handler=None,
            judge_retries_left=retries_left - 1,
        )


def refine_vector(module, tif_path, ref_gdf_4326, intent_text, *, outline_instruction=None,
                  max_steps=None, cancel_check=None, confirm_handler=None, progress_callback=None):
    """对外精修入口（模块级，兼容旧调用）：委派给 vlm_vector agent 单例。"""
    return get_agent(_AGENT).run(
        module=module, tif_path=tif_path, ref_gdf_4326=ref_gdf_4326,
        intent_text=intent_text, outline_instruction=outline_instruction,
        max_steps=max_steps, cancel_check=cancel_check,
        confirm_handler=confirm_handler, progress_callback=progress_callback,
    )


# ---------------- 会话支持（plan §6：向量会话落库） ----------------
def vector_conversation(conversation_id=None, title="矢量面精修"):
    """取或建 vlm_vector 会话；返回 (convo, restored_ref_polygons)。

    - 无 conversation_id → 自动创建 agent="vlm_vector" 会话（向量会话落库）；
    - 带 conversation_id → 从会话恢复上轮 refined_polygons 作为本轮参照面；
      会话不存在或非 vector 会话 → 返回 (None, None)，调用方转 404。
    """
    if conversation_id is not None:
        convo = Conversation.objects.filter(pk=conversation_id, agent=_AGENT).first()
        if convo is None:
            return None, None
    else:
        convo = Conversation.objects.create(agent=_AGENT, title=title)
    return convo, _last_refined_polygons(convo)


def _last_refined_polygons(convo):
    """取最近一条 vector_refine 结果的 refined_polygons（GeoJSON FeatureCollection 字符串）。"""
    for m in convo.messages.filter(role="assistant").exclude(data__isnull=True).order_by("-id")[:5]:
        d = m.data if isinstance(m.data, dict) else {}
        if d.get("mode") == "vector_refine" and d.get("refined_polygons"):
            return d["refined_polygons"]
    return None


def persist_vector_result(convo, result):
    """持久化 vlm_vector 会话结果（data 剥离 base64 预览图，同 _persist_sanitized 模式）。"""
    data = {k: v for k, v in result.items() if k not in ("orig_render", "refined_render")}
    data["mode"] = "vector_refine"
    text = "矢量面精修完成" if not result.get("degraded") else f"矢量面精修降级：{result.get('reason') or ''}"
    ConversationMessage.objects.create(
        conversation=convo, role="assistant",
        content=text, data=data, token_count=estimate_tokens(text),
    )
