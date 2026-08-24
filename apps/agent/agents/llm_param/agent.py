"""llm_param agent 主编排（原 service.py 编排部分）。

流程（对应策划方案阶段一 B1）：
  ① Lead 融合首轮决策（orchestrate.lead_decide，plan §8.8 取代独立 classify_intent）：
     一次返回四类意图（parse/kb/direct/search）+ 委派计划；
  ② parse：工具循环 select_module → lookup_region → extract_params → 参数预校验自纠错，
     附加 search_catalog / dispatch_image 影像目录工具；
  ③ kb：RAG 知识库检索（向量/关键词降级均随响应告知）→ 基于资料回答；
  ④ direct：LLM 直接回答；search：占位提示（预留联网搜索 tools 接入点）。

对话记忆（策划方案 6.5.1）：每次对话 = 一个 Conversation（agent="llm_param"，按
agent 字段隔离上下文）；无 conversation_id 时自动创建；上下文超阈值自动 compact；
所有降级（意图分类失败/向量检索降级/自动摘要失败）一律经 notices 告知用户，绝不静默。

agent 间协作：`_apply_vector_refinement` 经 AGENTS 注册表调
`get_agent("vlm_vector").run(...)`（不直接 import vlm_vector 内部模块）。
"""
import json
import logging
import re

from django.conf import settings
from django.db import transaction

from apps.foundation.geo.ref_vector import REF_MODEL_TYPES, query_ref_vector

from .. import get_agent
from ...models import Conversation, ConversationMessage
from ...util import cancel
from ...util.context import build_context, estimate_tokens, maybe_auto_summarize
from ...util.llm_client import LlmCancelled, chat_completion
from ..base import BaseAgent
from . import rag
from .orchestrate import (
    execute_plan,
    generate_unified_reply,
    lead_decide,
)
from .prompts import (
    _direct_prompt,
    _kb_prompt,
    _prev_params_message,
    _search_placeholder,
    _system_prompt,
    build_result_text,
    build_user_content,
)
from .schemas import MODULE_MAP, module_required_fields, module_schema
from .validate import validate_params

logger = logging.getLogger(__name__)

MAX_ROUNDS = 5
_AGENT = "llm_param"

# 模块切换信号词：命中即给模型开放 select_module 工具（否则 selected_module 已有值时会
# 把 select_module 隐藏，模型无法把「换成 XX 模块」落实为新模块，只能沿用旧模块 schema）。
_MODULE_SWITCH_RE = re.compile(
    r"换成|改用|换到|切到|切换到|切换为|改为|改成|换一个|换种|换用|换下|改回|不要用|别用"
)


def _current_user_text(messages):
    """取当前 user 消息文本（倒序找最后一个 role=user 消息），供模块切换信号判断。"""
    for m in reversed(messages or []):
        if isinstance(m, dict) and m.get("role") == "user":
            return str(m.get("content") or "")
    return ""


# ---------------- 参数预校验 / 结果组装 ----------------
def _extract_params(args, state):
    """extract_params 工具执行（编排侧，注入 ExtractParamsTool）：白名单过滤 + 校验 + 多轮合并。

    state：见 LlmParamAgent._run_tool_loop 的每请求状态 dict。
    返回 {"ok": bool, "errors": ..., "params": ...}；副作用写入 state["params"/"errors"/"confidence"]。
    """
    selected_module = state.get("selected_module")
    params = args.get("params") if isinstance(args.get("params"), dict) else args
    params = params if isinstance(params, dict) else {}
    # 剔除 schema 之外的杂散键（如 reasoning），避免 process 序列化器拒收
    if selected_module:
        allowed = set(module_schema(selected_module).get("properties", {}).keys())
        params = {k: v for k, v in params.items() if k in allowed}
    errs = validate_params(selected_module, params) if selected_module else {"_module": ["未选择模块"]}
    # 多轮增量修改：本轮新值优先覆盖，未提及字段继承上一轮已确认值（代码兜底）
    # 只要同模块多轮就尝试合并——不依赖本轮 errs：即使本轮 extract 校验通过，
    # 也可能漏掉上轮已确认的可选字段（如 province），漏合并会丢失已确认参数。
    if selected_module == state.get("prev_module") and isinstance(state.get("prev_params"), dict):
        merged = {**state["prev_params"], **params}
        merged_errs = validate_params(selected_module, merged)
        if not merged_errs:
            params = merged
            errs = None
    state["params"] = params
    state["errors"] = errs
    if errs:
        state["confidence"] = "medium"
    return {"ok": not errs, "errors": errs, "params": params}


def _build_result(module_key, params, errors, confidence, region_hits, actions=None):
    params = params or {}
    missing = []
    suggested = []
    if module_key:
        meta = MODULE_MAP.get(module_key, {})
        missing = [
            name for name in module_required_fields(module_key)
            if params.get(name) in (None, "", [])
        ]
        if missing:
            suggested = [
                f"{meta.get('label', module_key)} 缺少必填参数「{name}」，请补充（例如省份：江西）"
                for name in missing
            ]
    result = {
        "module": module_key,
        "params": params,
        "confidence": confidence,
        "missing_fields": missing,
        "errors": errors,
        "suggested_questions": suggested,
    }
    if region_hits:
        result["region"] = [
            {"name": e["name"], "bbox": e["bbox"], "note": e["note"]} for e in region_hits
        ]
    if actions:
        result["actions"] = actions
    return result


def _last_parse_result(convo):
    """取最近一条 assistant parse 消息的 (module, params)；无则返回 (None, None)。

    供多轮增量参数修改：用户纠正/调整参数时，以这一轮的已确认参数为继承底子。
    """
    msgs = (
        convo.messages.filter(role="assistant")
        .exclude(data__isnull=True)
        .order_by("-id")[:3]
    )
    for m in msgs:
        d = m.data if isinstance(m.data, dict) else {}
        if d.get("mode") == "parse":
            return d.get("module"), d.get("params")
    return None, None


def _classify_context(conversation_id) -> dict | None:
    """构建意图分类上下文：上一轮是否参数解析、已确认参数、最近消息。无 llm_param 会话返回 None。"""
    if not conversation_id:
        return None
    try:
        convo = Conversation.objects.get(pk=conversation_id, agent=_AGENT)
    except Conversation.DoesNotExist:
        return None
    prev_module, prev_params = _last_parse_result(convo)
    recent = [
        {"role": m.role, "content": m.content}
        for m in convo.messages.filter(role__in=["user", "assistant"]).order_by("-id")[:3]
    ]
    recent.reverse()
    return {
        "prev_is_parse": prev_module is not None,
        "prev_params": prev_params,
        "recent": recent,
    }


def _rag_search(message):
    """知识库检索，返回 (hits, notice)。notice 为降级/异常告知文本（None 表示正常）。"""
    hits, notice = rag.get_knowledge_base().search(message)
    return hits, notice


# ---------------- 矢量面精修 + 轻量 bbox 判断 ----------------
def _coarse_bbox_from_result(result) -> str:
    """取解析结果的粗 bbox（字符串 minlon,minlat,maxlon,maxlat）。

    优先 LLM 在 extract_params 输出的 params.bbox；缺失时回退 lookup_region
    地名库命中的 region[0].bbox（列表 → 逗号分隔字符串）。无粗框返回 None。
    """
    params = result.get("params") or {}
    coarse = params.get("bbox")
    if coarse:
        return str(coarse)
    region = result.get("region") or []
    if region and region[0].get("bbox"):
        return ",".join(str(v) for v in region[0]["bbox"])
    return None


def _check_bbox(result, tif_path):
    """轻量 bbox 本地判断（零 VLM）：有效性 + 与影像相交。

    bbox 裁剪只需判断是否符合用户描述并决策，不跑 VLM 像素精修。
    返回 {valid, reason, bbox}。
    """
    coarse = _coarse_bbox_from_result(result)
    if not coarse:
        return {"valid": False, "reason": "解析未产出 bbox，将按全幅处理", "bbox": None}
    parts = [p.strip() for p in str(coarse).split(",")]
    try:
        w, s, e, n = (float(p) for p in parts)
    except (TypeError, ValueError):
        return {"valid": False, "reason": "bbox 格式非法（需 minlon,minlat,maxlon,maxlat）", "bbox": coarse}
    if not (-180 <= w <= 180 and -180 <= e <= 180 and -90 <= s <= 90 and -90 <= n <= 90):
        return {"valid": False, "reason": "bbox 经纬度越界", "bbox": coarse}
    if w >= e or s >= n:
        return {"valid": False, "reason": "bbox 范围倒置（min>=max）", "bbox": coarse}
    # 与影像范围相交校验（可选，影像无 CRS 时跳过）
    try:
        from apps.foundation.geo.raster import tif_bounds_4326
        tb = tif_bounds_4326(str(tif_path))
        if tb and not (w < tb[2] and e > tb[0] and s < tb[3] and n > tb[1]):
            return {"valid": False, "reason": "bbox 与影像范围不相交", "bbox": coarse}
    except Exception:  # noqa: BLE001 —— 影像范围校验失败不阻断
        pass
    return {"valid": True, "reason": "bbox 校验通过，可按此范围裁剪", "bbox": coarse}


def _apply_vector_refinement(result, tif_path, message, cancel_check=None):
    """解析出模块+区域且带 TIF 原图时：轻量校验 bbox + VLM 精修参照矢量面。

    - bbox 仅做本地判断（零 VLM token），写回 data["bbox_check"]；
    - 参照矢量面（s_features/common_user_vectors）由 vlm_vector agent 判断漏加/多余并增删，
      写回 data["vector_refinement"]（orig/refined GeoJSON + confidence）；
    - 无模块/无参照/精修失败 → vector_refinement.skipped；绝不抛异常
      （用户取消的 LlmCancelled 除外，上抛由视图转为 cancelled 响应）。
    """
    module = result.get("module")
    params = result.get("params") or {}
    data = dict(result)
    data["bbox_check"] = _check_bbox(result, tif_path)

    if not module:
        return _with_vector_skipped(data, "未选择模块")
    model_type = REF_MODEL_TYPES.get(module)
    if not model_type:
        return _with_vector_skipped(data, f"模块 {module} 无 PG 参照矢量面，跳过精修")

    province = str(params.get("province") or params.get("areaname") or params.get("name") or "").strip() or None
    area_name = str(params.get("area_name") or params.get("areaname") or "").strip() or None
    try:
        ref_gdf = query_ref_vector(model_type, province, area_name, tif_path)
    except Exception as exc:  # noqa: BLE001
        logger.warning("ref_vector 查询失败已跳过: %s", exc)
        return _with_vector_skipped(data, f"参照矢量面查询失败：{exc}")

    vector_agent = get_agent("vlm_vector")
    if vector_agent is None:
        return _with_vector_skipped(data, "vlm_vector agent 未注册，跳过精修")
    try:
        refinement = vector_agent.run(
            module=module, tif_path=tif_path, ref_gdf_4326=ref_gdf,
            intent_text=message, cancel_check=cancel_check,
        )
        data["vector_refinement"] = refinement
    except LlmCancelled:
        raise
    except Exception as exc:  # noqa: BLE001 —— 精修容错，绝不中断 parse
        logger.warning("vector refine 失败已跳过: %s", exc)
        data["vector_refinement"] = {
            "skipped": True, "reason": f"VLM 矢量面精修失败：{exc}",
        }
    return data


def _with_vector_skipped(data, reason):
    data["vector_refinement"] = {"skipped": True, "reason": reason}
    return data


def _persist_sanitized(data):
    """持久化前剥离 vector_refinement 的 base64 预览图（响应保留、DB 精简）。

    orig_render/refined_render 为 1024px JPEG base64，单张可达数百 KB；若随 data 落库
    conversation_message.data（MySQL JSONField）会显著撑大库且恢复会话时全量回传。
    返回浅拷贝，原 data 不变（HTTP 响应仍带预览）。
    """
    vr = data.get("vector_refinement")
    if isinstance(vr, dict):
        vr = {k: v for k, v in vr.items() if k not in ("orig_render", "refined_render")}
    out = dict(data)
    out["vector_refinement"] = vr
    return out


# ---------------- 主编排 Agent ----------------
class LlmParamAgent(BaseAgent):
    name = "llm_param"
    description = "LLM 遥感参数智能解析（含 RAG 问答/直接回答/搜索占位）"
    tool_names = (
        "select_module", "lookup_region", "lookup_ref_region",
        "extract_params", "search_catalog", "dispatch_image",
        "delegate_to_agent",
    )

    @property
    def model(self):
        return getattr(settings, "LLM_MODEL", None)

    def run(self, message, history=None, module=None, files=None,
            conversation_id=None, tif_path=None, approved_plan=None,
            confirm_handler=None):
        """主编排入口：意图分类 → 计划循环 / 旧路径全持久化（原 run_parse）。

        - 每次对话 = 一个 Conversation（agent="llm_param"），会话间无上下文联系；
        - 无 conversation_id 时自动创建会话（history 参数保留签名但不再使用）；
        - tif_path：可选，TIF 原图路径，解析出粗 bbox 后触发 VLM 矢量面精修；
        - approved_plan：可选，用户确认的委派计划（含 steps），提供后跳过计划段直接执行；
        - 分类结合既有会话上下文：识别参数修正句（以最新一轮为准），并避免把闲聊/提问误判为参数检测。
        """
        context = _classify_context(conversation_id)
        # 带 approved_plan 时是「确认计划」：跳过 lead_decide（避免多余 LLM 调用），
        # 直接走 parse 分支执行已确认的委派计划
        if approved_plan:
            intent, notice, decision = "parse", None, None
        else:
            # 融合首轮决策（plan §8.8）：一次编排调用返回 intent + 委派计划，
            # 替代原 classify_intent（独立 64-token）+ generate_plan（计划段）
            decision = lead_decide(message, module, context=context, tif_path=tif_path)
            intent = decision.get("intent") or "parse"
            notice = decision.get("notice")
        if not conversation_id:
            conversation_id = Conversation.objects.create(agent=_AGENT).id
        # 清理上一轮遗留的取消标记，避免误取消本轮请求
        cancel.clear(conversation_id, agent=_AGENT)
        return self._run_persistent(
            conversation_id, message, module, files, intent, notice,
            tif_path=tif_path, decision=decision, approved_plan=approved_plan,
            confirm_handler=confirm_handler,
        )

    def _run_persistent(self, conversation_id, message, module, files, intent="parse",
                        classify_notice=None, tif_path=None, decision=None, approved_plan=None,
                        confirm_handler=None):
        """全持久化路径：整轮在会话行锁内串行化，避免并发双触发摘要/交错追加。

        user 消息先落库（LLM 失败也留痕）；assistant 消息双写 content（展示文本）
        + data（结构化结果）。按意图分发 parse / kb / direct / search 四个分支，
        所有降级统一收集到 notices 随响应告知用户。

        parse 分支新增计划循环（plan §8.2）：
        - AGENT_PLAN_REQUIRE_APPROVAL=true 且无 approved_plan → 生成计划返回 awaiting_approval
        - 带 approved_plan → 执行委派计划 + 统一回复
        - 否 → 旧路径工具循环（兼容 AGENT_PLAN_REQUIRE_APPROVAL=false）

        取消：cancel_check 轮询 Redis 取消标记（用户点击「停止」写入），命中抛
        LlmCancelled 中断本轮（事务回滚，user 消息不落库——用户主动停止）。
        """
        cancel_check = lambda: cancel.check(conversation_id, agent=_AGENT)  # noqa: E731
        with transaction.atomic():
            convo = Conversation.objects.filter(agent=_AGENT).select_for_update().get(pk=conversation_id)
            user_content = build_user_content(message, files)
            ConversationMessage.objects.create(
                conversation=convo, role="user",
                content=user_content, token_count=estimate_tokens(user_content),
            )
            notices = [n for n in [classify_notice] if n]

            if intent == "kb":
                hits, rag_notice = _rag_search(message)
                if rag_notice:
                    notices.append(rag_notice)
                system_prompt = _kb_prompt(hits)
                ctx = build_context(convo, system_prompt)
                msg = chat_completion(ctx["messages"], cancel_check=cancel_check)  # 无 tools：纯知识问答
                reply = msg.get("content") or "（未能生成回答）"
                data = {
                    "mode": "kb",
                    "reply": reply,
                    "sources": [
                        {"source": h["source"], "title": h["title"], "score": h.get("score")}
                        for h in hits
                    ],
                }
                text = reply
            elif intent == "direct":
                system_prompt = _direct_prompt()
                ctx = build_context(convo, system_prompt)
                msg = chat_completion(ctx["messages"], cancel_check=cancel_check)  # 无 tools：直接回答
                reply = msg.get("content") or "（未能生成回答）"
                data = {"mode": "direct", "reply": reply}
                text = reply
            elif intent == "search":
                reply = _search_placeholder()
                system_prompt = _direct_prompt()
                ctx = build_context(convo, system_prompt)
                data = {"mode": "search", "reply": reply}
                text = reply
            else:
                system_prompt = _system_prompt()
                ctx = build_context(convo, system_prompt)
                prev_module, prev_params = _last_parse_result(convo)

                # ---- Lead 融合首轮决策（plan §8.8）----
                # lead_decide 已一次性返回 {intent, plan?, steps?, awaiting_approval?}；
                # 这里仅在 decision 声明需要确认（awaiting_approval 且未带 approved_plan 且带 TIF）时
                # 进入待确认计划态；否则回旧路径 parse（§8.10「未确认计划不执行子 agent」）。
                plan_returned = False
                if (
                    decision
                    and decision.get("awaiting_approval")
                    and not approved_plan
                    and tif_path
                ):
                    convo.status = Conversation.Status.PLANNING
                    convo.save(update_fields=["status", "updated_at"])
                    data = {
                        "mode": "plan",
                        "plan": decision.get("plan", ""),
                        "steps": decision.get("steps", []),
                        "awaiting_approval": True,
                    }
                    text = decision.get("plan", "")
                    plan_returned = True

                if not plan_returned and approved_plan:
                    # 执行段：按已确认计划委派子 agent（同步）
                    convo.status = Conversation.Status.EXECUTING
                    convo.save(update_fields=["status", "updated_at"])

                    # 先跑旧路径工具循环，获取模块/参数/区域上下文
                    result = self._run_tool_loop(
                        ctx["messages"], module,
                        prev_module=prev_module, prev_params=prev_params,
                        cancel_check=cancel_check, confirm_handler=confirm_handler,
                    )
                    data = dict(result)

                    # 组装委派上下文
                    orchestrate_ctx = {
                        "conversation_id": conversation_id,
                        "tif_path": tif_path,
                        "module": result.get("module"),
                        "params": result.get("params"),
                        "region": result.get("region"),
                    }
                    try:
                        trace = execute_plan(
                            approved_plan.get("steps") or [],
                            orchestrate_ctx,
                            cancel_check=cancel_check,
                        )
                        data["agent_trace"] = trace["agent_trace"]
                    except LlmCancelled:
                        convo.status = Conversation.Status.CANCELLED
                        convo.save(update_fields=["status", "updated_at"])
                        raise

                    # 参照矢量面精修：如果计划中没有 vlm_vector 或 tif_path 存在，
                    # 仍走旧路径自动精修（兼容旧行为）
                    if getattr(settings, "VECTOR_REFINE_ENABLED", True) and tif_path:
                        has_vector_step = any(
                            s.get("agent") == "vlm_vector"
                            for s in (approved_plan.get("steps") or [])
                        )
                        if not has_vector_step:
                            try:
                                data.update(_apply_vector_refinement(
                                    result, tif_path, message, cancel_check=cancel_check,
                                ))
                            except LlmCancelled:
                                convo.status = Conversation.Status.CANCELLED
                                convo.save(update_fields=["status", "updated_at"])
                                raise
                            except Exception as exc:  # noqa: BLE001
                                logger.warning("vector refine 失败已跳过: %s", exc)

                    data["mode"] = "parse"
                    # Lead 统一回复（替代 build_result_text 模板），响应与消息 content 双写
                    text = generate_unified_reply(
                        data.get("agent_trace") or [], convo, cancel_check=cancel_check,
                    )
                    data["reply"] = text
                    convo.status = Conversation.Status.DONE
                    convo.save(update_fields=["status", "updated_at"])
                elif not plan_returned:
                    # 旧路径：无计划要求 / 无 TIF / 计划降级 时不触发计划
                    result = self._run_tool_loop(
                        ctx["messages"], module,
                        prev_module=prev_module, prev_params=prev_params,
                        cancel_check=cancel_check, confirm_handler=confirm_handler,
                    )
                    data = dict(result)
                    # 参照矢量面精修（VLM 判断漏加/多余）+ 轻量 bbox 判断：带 TIF 原图时触发
                    if getattr(settings, "VECTOR_REFINE_ENABLED", True) and tif_path:
                        try:
                            data.update(_apply_vector_refinement(
                                result, tif_path, message, cancel_check=cancel_check,
                            ))
                        except LlmCancelled:
                            raise
                        except Exception as exc:  # noqa: BLE001 —— 精修容错，绝不中断 parse
                            logger.warning("vector refine 失败已跳过: %s", exc)
                    data["mode"] = "parse"
                    text = build_result_text(data, prev_params=prev_params)

            asst_msg = ConversationMessage.objects.create(
                conversation=convo, role="assistant",
                content=text, data=_persist_sanitized(data), token_count=estimate_tokens(text),
            )
            if not convo.title:
                convo.title = user_content[:30]
            # 主回复已完成但用户已点击「停止」：跳过后续自动摘要，避免白跑一次 LLM
            if cancel_check():
                raise LlmCancelled("用户已停止本轮对话")
            sm = maybe_auto_summarize(convo, system_prompt)
            if sm.get("failed"):
                notices.append(sm.get("error", "上下文自动压缩失败"))
            # 摘要触发时 context_percent 已由 _apply_summary 刷新并落库
            ctx_percent = sm["context_percent"] if sm["triggered"] else ctx["context_percent"]
            convo.context_percent = ctx_percent
            convo.save(update_fields=["context_percent", "title", "updated_at"])

        result = {
            **data,
            "conversation_id": convo.id,
            "context_percent": ctx["context_percent"],
            "summary_triggered": sm["triggered"],
            "summary": convo.summary_text,
            "assistant_message_id": asst_msg.id,
        }
        if notices:
            result["notices"] = notices
        return result

    def _run_tool_loop(self, messages, module, prev_module=None, prev_params=None,
                       cancel_check=None, confirm_handler=None):
        """param agent 的 parse 工具循环（复用 BaseAgent.run_tool_loop 骨架）。

        messages 末元素约定为「当前 user 消息」；循环内追加 tool 往返。
        prev_module/prev_params：上一轮解析已确认的模块与参数，注入上下文供
        用户纠正/调整参数时继承未提及字段（增量修改，以最新一轮为准）。
        cancel_check：可选取消回调，每轮 LLM 调用前检查，命中抛 LlmCancelled。
        返回结构化 result dict。
        """
        state = {
            "selected_module": module or prev_module or None,
            "prev_module": prev_module,
            "prev_params": prev_params,
            "params": None,
            "errors": None,
            "confidence": "high",
            "seen_regions": {},
            "actions": [],  # search_catalog / dispatch_image 等工具动作，随结果返回前端展示
            "result": None,  # extract 成功/无重试失败时提前产出的 result
        }
        by_name = {t.name: t for t in self._tools}

        def build_tools(step):
            base = []
            if getattr(settings, "LLM_GAZETTEER_ENABLED", True) and "lookup_region" in by_name:
                base.append(by_name["lookup_region"])
            # 模块切换：用户消息含换模块信号词时即使已有 selected_module 也开放
            # select_module，否则模型无法把「换成 XX 模块」落实为新模块。
            if "select_module" in by_name and (
                not state["selected_module"]
                or _MODULE_SWITCH_RE.search(_current_user_text(messages))
            ):
                base.append(by_name["select_module"])
            if getattr(settings, "REF_DICT_ENABLED", True) and "lookup_ref_region" in by_name:
                base.append(by_name["lookup_ref_region"])
            base.append(by_name["search_catalog"])
            base.append(by_name["dispatch_image"])
            if state["selected_module"] and "extract_params" in by_name:
                base.append(by_name["extract_params"])
            return [t.spec(state) for t in base]

        def handle_tool_calls(tool_calls, messages, step):
            # 先处理 select_module / lookup_region / lookup_ref_region / search_catalog /
            # dispatch_image，再处理 extract_params，避免同轮先后依赖
            for tc in tool_calls:
                fn = tc.get("function") or {}
                name = fn.get("name") or ""
                try:
                    args = json.loads(fn.get("arguments") or "{}")
                except json.JSONDecodeError:
                    args = {}
                if name == "extract_params":
                    continue
                tool = by_name.get(name)
                if tool is None:
                    continue
                # 执行期模型校验：不匹配返回错误不进 LLM（plan §4）
                if not tool.check_model(self.model):
                    result = {"error": f"该工具仅允许模型 {tool.allowed_models} 调用"}
                else:
                    result = tool.run(args, state)
                if name == "select_module":
                    messages.append(self._assistant(tc))
                    messages.append(self._tool_result(tc, f"已选择模块 {state['selected_module'] or ''}"))
                    continue
                if name == "lookup_region":
                    for hit in result:
                        state["seen_regions"][hit["name"]] = hit
                elif name in ("search_catalog", "dispatch_image"):
                    state["actions"].append({"action": name, **result})
                messages.append(self._assistant(tc))
                messages.append(self._tool_result(tc, json.dumps(result, ensure_ascii=False)))
            # 第二遍：extract_params（需在 select_module 更新之后）
            for tc in tool_calls:
                fn = tc.get("function") or {}
                name = fn.get("name") or ""
                if name != "extract_params":
                    continue
                try:
                    args = json.loads(fn.get("arguments") or "{}")
                except json.JSONDecodeError:
                    args = {}
                tool = by_name.get("extract_params")
                if tool is None:
                    continue
                result = tool.run(args, state)
                messages.append(self._assistant(tc))
                if result.get("ok"):
                    state["result"] = _build_result(
                        state["selected_module"], state["params"], None, state["confidence"],
                        list(state["seen_regions"].values()), state["actions"],
                    )
                    messages.append(self._tool_result(tc, json.dumps({"ok": True}, ensure_ascii=False)))
                    return True
                if not getattr(settings, "LLM_RETRY", True):
                    state["result"] = _build_result(
                        state["selected_module"], state["params"], state["errors"],
                        state["confidence"], list(state["seen_regions"].values()), state["actions"],
                    )
                    messages.append(self._tool_result(
                        tc, json.dumps({"ok": False, "errors": state["errors"]}, ensure_ascii=False)))
                    return True
                messages.append(self._tool_result(
                    tc, json.dumps({"ok": False, "errors": result["errors"]}, ensure_ascii=False)))
            return False

        if prev_module and prev_params:
            messages.append(_prev_params_message(prev_module, prev_params))

        self.run_tool_loop(
            messages,
            chat_func=lambda msgs, tools, choice, step: chat_completion(
                msgs, tools=tools, tool_choice=choice, cancel_check=cancel_check,
            ),
            build_tools=build_tools,
            handle_tool_calls=handle_tool_calls,
            max_steps=MAX_ROUNDS,
            cancel_check=cancel_check,
            confirm_handler=confirm_handler,
        )

        # 本轮未产出新参数：保留上一轮已确认参数（用户可能只是咨询/补充，参数不得丢失）
        if state["result"] is not None:
            return state["result"]
        if state["params"] is not None:
            return _build_result(
                state["selected_module"], state["params"], state["errors"], state["confidence"],
                list(state["seen_regions"].values()), state["actions"],
            )
        if state["selected_module"] == prev_module and isinstance(prev_params, dict):
            return _build_result(
                state["selected_module"], dict(prev_params), state["errors"], state["confidence"],
                list(state["seen_regions"].values()), state["actions"],
            )
        result = {
            "module": state["selected_module"],
            "params": {},
            "confidence": "low",
            "errors": {"_message": ["大模型未能提取到参数，请换一种描述方式"]},
            "missing_fields": [],
            "suggested_questions": ["请描述具体检测需求，例如：帮我分析太湖西北部叶绿素浓度"],
            "region": list(state["seen_regions"].values()),
        }
        if state["actions"]:
            result["actions"] = state["actions"]
        return result


def extract_single_shot(message, *, module=None, prev_module=None, prev_params=None,
                        conversation_id=None, tif_path=None, cancel_check=None,
                        revision_note=None):
    """单轮参数提取（§12.2/§12.5 裁剪后 llm_param 的唯一对外能力）。

    与 `run`/`run_parse` 的多轮持久化不同：不进 Conversation、不做意图分发/计划/统一
    回复，只做「模块选择 + 参数提取」并返回结构化 result。供 **Lead 参数审核门
    （orchestrate.param_gate）** 回灌重新提取，也是 Lead 可委派 llm_param 的入口
    （§12.2 并入可委派目录）。

    - revision_note：可选修正指令，注入 user 消息末尾，要求 LLM 按修正调整后重提；
    - prev_module/prev_params：继承上轮已确认字段（用户纠正/调整时增量修改）。
    """
    agent = get_agent("llm_param")
    if agent is None:
        return {
            "module": module, "params": {},
            "errors": {"_module": ["llm_param 未注册，无法提取参数"]},
            "confidence": "low",
        }
    user = build_user_content(message, None)
    if revision_note:
        user = f"{user}\n\n修正要求：{revision_note}（请按此调整后调用 extract_params 重新提取）"
    messages = [
        {"role": "system", "content": _system_prompt()},
        {"role": "user", "content": user},
    ]
    return agent._run_tool_loop(
        messages, module=module, prev_module=prev_module, prev_params=prev_params,
        cancel_check=cancel_check,
    )


def run_parse(message, history=None, module=None, files=None, conversation_id=None,
              tif_path=None, approved_plan=None, approved_workflow=None):
    """对外入口（模块级，兼容旧调用）：委派给 Lead 主智能体单例（§12 Lead=唯一对话出口）。

    approved_workflow：R1 确认的固定流水线（含 workflow_id/inputs）→ 启动；workflow_id 为空
    表确认「按通用编排执行」→ 走通用 parse。
    """
    from ..lead.agent import run_lead_parse

    return run_lead_parse(
        message, history=history, module=module, files=files,
        conversation_id=conversation_id, tif_path=tif_path, approved_plan=approved_plan,
        approved_workflow=approved_workflow,
    )
