"""Lead 主 Agent（plan §12）：对话唯一出口 + 决策-执行-感知主循环。

与 llm_param 的边界（§12.2）：llm_param 收编为**单轮参数提取器**（`extract_single_shot`，
不进 Conversation、不做意图分发/计划/统一回复）；本模块承担原 llm_param 的全部编排职责：

- **LeadAgent.run**：融合首轮决策（lead_decide）→ 分发 kb/direct/search/parse；
- **parse**：计划循环（awaiting_approval → 前端确认带 approved_plan 重发）
  → 参数审核门（param_gate §12.5）→ 主循环执行（run_main_loop §12.6，委派子 agent +
  Lead 直属 execute_algorithm + 感知收敛）→ 统一回复；
- 全持久化（Conversation agent="lead" 隔离上下文）、取消、自动摘要、降级 notices 随响应告知。

`_AGENT` 恒 "lead"：Conversation / cancel / execstate 均以 lead 为键，与 llm_param 会话
完全隔离。运行 `run_lead_parse` 模块级入口（run_parse 改派至此）。
"""
import logging

from django.conf import settings
from django.db import transaction

from apps.foundation.geo.ref_vector import REF_MODEL_TYPES, query_ref_vector

from ...agents import get_agent
from ...models import Conversation, ConversationMessage
from ...util import cancel
from ...util.context import build_context, estimate_tokens, maybe_auto_summarize
from ...util.llm_client import LlmCancelled, chat_completion
from ..base import BaseAgent
from ..llm_param.agent import extract_single_shot
from ..llm_param.prompts import build_user_content
from ..llm_param.prompts import build_result_text
from .prompts import (
    _direct_prompt,
    _kb_prompt,
    _search_placeholder,
)
from . import rag
from .orchestrate import (
    execute_plan,
    generate_unified_reply,
    lead_decide,
    param_gate,
    run_main_loop,
)

logger = logging.getLogger(__name__)

_AGENT = "lead"
MAX_ROUNDS = 3


def _last_parse_result(convo):
    """取最近一条 assistant parse 消息的 (module, params)，供多轮增量参数继承。"""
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
    """构建意图判定上下文（上一轮是否解析/已确认参数/最近消息）；无 lead 会话返回 None。"""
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
        "selected_module": module_from_prev(prev_module),
        "locked_module": None,
    }


def module_from_prev(prev_module):
    """上下文辅助：把上一轮已确认模块透出给 lead_decide 背景。"""
    return prev_module or None


def _persist_sanitized(data):
    """持久化前剥离 vector_refinement 的 base64 预览图（响应保留、DB 精简）。"""
    vr = data.get("vector_refinement")
    if isinstance(vr, dict):
        vr = {k: v for k, v in vr.items() if k not in ("orig_render", "refined_render")}
    out = dict(data)
    out["vector_refinement"] = vr
    return out


class LeadAgent(BaseAgent):
    name = _AGENT
    description = "Lead 主编排助手：遥感检测意图判定 + 委派子智能体 + 主循环执行"
    tool_names: tuple[str, ...] = ()

    @property
    def model(self):
        return getattr(settings, "LEAD_MODEL", None) or getattr(settings, "LLM_MODEL", None)

    def run(self, message, history=None, module=None, files=None,
            conversation_id=None, tif_path=None, approved_plan=None,
            cancel_check=None):
        """Lead 对话入口：lead_decide → 分发 → parse（计划循环+参数门+主循环）。

        - approved_plan：用户确认的委派计划，提供后跳过 lead_decide 直接 parse；
        - 返回 dict（含 conversation_id/context_percent/notices 等），语义同旧 run_parse。
        """
        context = _classify_context(conversation_id)
        if approved_plan:
            intent, notice, decision = "parse", None, None
        else:
            decision = lead_decide(message, module, context=context, tif_path=tif_path)
            intent = decision.get("intent") or "parse"
            notice = decision.get("notice")
        if not conversation_id:
            conversation_id = Conversation.objects.create(agent=_AGENT).id
        cancel.clear(conversation_id, agent=_AGENT)
        return self._run_persistent(
            conversation_id, message, module, files, intent, notice,
            tif_path=tif_path, decision=decision, approved_plan=approved_plan,
            cancel_check=cancel_check,
        )

    # ---------------- 全持久化主分发 ----------------
    def _run_persistent(self, conversation_id, message, module, files, intent="parse",
                        classify_notice=None, tif_path=None, decision=None, approved_plan=None,
                        cancel_check=None):
        cancel_check = cancel_check or (lambda: cancel.check(conversation_id, agent=_AGENT))
        with transaction.atomic():
            # Lead 是唯一对话出口：接受前端传回的已有会话（可能仍是 llm_param/旧默认 agent），
            # 按 pk 复用以继承历史消息，并迁移其归属 agent=lead（此后上下文按 lead 隔离）。
            convo = Conversation.objects.select_for_update().get(pk=conversation_id)
            if convo.agent != _AGENT:
                convo.agent = _AGENT
                convo.save(update_fields=["agent", "updated_at"])
            user_content = build_user_content(message, files)
            ConversationMessage.objects.create(
                conversation=convo, role="user",
                content=user_content, token_count=estimate_tokens(user_content),
            )
            notices = [n for n in [classify_notice] if n]
            ctx_percent = getattr(convo, "context_percent", None)

            if intent == "kb":
                data, text = self._kb(convo, message, notices, cancel_check)
            elif intent == "direct":
                data, text = self._direct(convo, message, cancel_check)
            elif intent == "search":
                data, text = self._search()
            else:
                data, text = self._parse(
                    convo, message, module, tif_path,
                    decision=decision, approved_plan=approved_plan,
                    cancel_check=cancel_check, notices=notices,
                )

            asst_msg = ConversationMessage.objects.create(
                conversation=convo, role="assistant",
                content=text, data=_persist_sanitized(data), token_count=estimate_tokens(text),
            )
            if not convo.title:
                convo.title = user_content[:30]
            if cancel_check():
                raise LlmCancelled("用户已停止本轮对话")
            sm = maybe_auto_summarize(convo, "")
            if sm.get("failed"):
                notices.append(sm.get("error", "上下文自动压缩失败"))
            ctx_percent = sm["context_percent"] if sm["triggered"] else (
                ctx_percent if ctx_percent is not None else convo.context_percent
            )
            convo.context_percent = ctx_percent
            convo.save(update_fields=["context_percent", "title", "updated_at"])

        result = {
            **data,
            "conversation_id": convo.id,
            "context_percent": ctx_percent,
            "summary_triggered": sm["triggered"],
            "summary": convo.summary_text,
            "assistant_message_id": asst_msg.id,
        }
        if notices:
            result["notices"] = notices
        return result

    # ---------------- kb / direct / search ----------------
    def _kb(self, convo, message, notices, cancel_check):
        hits, rag_notice = rag.get_knowledge_base().search(message)
        if rag_notice:
            notices.append(rag_notice)
        system_prompt = _kb_prompt(hits)
        ctx = build_context(convo, system_prompt)
        msg = chat_completion(ctx["messages"], cancel_check=cancel_check)
        reply = msg.get("content") or "（未能生成回答）"
        return {
            "mode": "kb",
            "reply": reply,
            "sources": [
                {"source": h["source"], "title": h["title"], "score": h.get("score")}
                for h in hits
            ],
        }, reply

    def _direct(self, convo, message, cancel_check):
        system_prompt = _direct_prompt()
        ctx = build_context(convo, system_prompt)
        msg = chat_completion(ctx["messages"], cancel_check=cancel_check)
        reply = msg.get("content") or "（未能生成回答）"
        return {"mode": "direct", "reply": reply}, reply

    def _search(self):
        reply = _search_placeholder()
        return {"mode": "search", "reply": reply}, reply

    # ---------------- parse：计划循环 + 参数门 + 主循环 ----------------
    def _parse(self, convo, message, module, tif_path, *, decision, approved_plan,
               cancel_check, notices):
        prev_module, prev_params = _last_parse_result(convo)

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
            return data, decision.get("plan", "")

        convo.status = Conversation.Status.EXECUTING
        convo.save(update_fields=["status", "updated_at"])

        # 单轮参数提取（Lead 委派/审核门共用；llm_param 已收编为提取器）
        extracted = extract_single_shot(
            message, module=module, prev_module=prev_module, prev_params=prev_params,
            conversation_id=convo.id, tif_path=tif_path, cancel_check=cancel_check,
        )
        module = extracted.get("module") or module
        params = extracted.get("params") or {}

        # ---- 参数审核门（§12.5）：L0 校验 + L1 LLM 复核 + 回灌重提 ----
        gate = param_gate(
            module, params, message,
            conversation_id=convo.id, tif_path=tif_path, cancel_check=cancel_check,
        )
        module = gate.get("module") or module
        params = gate.get("params") or {}
        if gate.get("audit"):
            notices.extend(
                f"[参数审核 L1] {a.get('reason')}" for a in gate["audit"]
                if a.get("stage", "").startswith("L1") and not a.get("ok")
            )

        orchestrate_ctx = {
            "conversation_id": convo.id,
            "tif_path": tif_path,
            "module": module,
            "params": params,
            "region": extracted.get("region"),
        }

        try:
            if approved_plan and (approved_plan.get("steps") or []):
                # 用户已确认委派计划：按计划并行委派
                trace = execute_plan(
                    approved_plan["steps"], orchestrate_ctx, cancel_check=cancel_check,
                )
                loop_out = {
                    "agent_trace": trace["agent_trace"],
                    "degradations": trace.get("degradations") or [],
                    "loop_history": [],
                    "converge": {"precise": True, "reason": "按已确认计划执行完成"},
                }
            else:
                # 未带确认计划 → 主循环（决策已在前置，这里执行待办；TIF 驱动参数
                # 由 planner 规划，参照面由 vlm_vector 精修，Lead 直属 execute 建任务）
                loop_out = run_main_loop(
                    message, module, params, tif_path, convo.id,
                    cancel_check=cancel_check, max_rounds=MAX_ROUNDS,
                )
        except LlmCancelled:
            convo.status = Conversation.Status.CANCELLED
            convo.save(update_fields=["status", "updated_at"])
            raise

        data = {
            "mode": "parse",
            "module": module,
            "params": params,
            "confidence": extracted.get("confidence"),
            "missing_fields": extracted.get("missing_fields") or [],
            "errors": extracted.get("errors"),
            "region": extracted.get("region"),
            "agent_trace": loop_out["agent_trace"],
            "loop_history": loop_out.get("loop_history") or [],
            "converge": loop_out.get("converge"),
            "degradations": loop_out.get("degradations") or [],
            "lead_direct": loop_out.get("lead_direct") or [],
        }
        # 回复策略：有委派 trace → Lead 统一回复；有实际建任务（Lead 直属执行）→ 汇报任务；
        # 无执行（仅参数解析，如无 TIF / 无模块）→ 回退参数解析文本（build_result_text）
        executed_direct = [d for d in data["lead_direct"] if d.get("task_id")]
        if data["agent_trace"]:
            text = generate_unified_reply(data["agent_trace"], convo, cancel_check=cancel_check)
        elif executed_direct:
            task_ids = [d["task_id"] for d in executed_direct]
            text = f"已创建算法任务执行（任务号：{', '.join(str(t) for t in task_ids)}）。"
        else:
            text = build_result_text(data, prev_params=prev_params)
        data["reply"] = text
        convo.status = Conversation.Status.DONE
        convo.save(update_fields=["status", "updated_at"])
        return data, text


def run_lead_parse(message, history=None, module=None, files=None, conversation_id=None,
                   tif_path=None, approved_plan=None):
    """对外入口（模块级，兼容旧调用）：委派给 Lead 主智能体单例。"""
    return get_agent("lead").run(
        message, history=history, module=module, files=files,
        conversation_id=conversation_id, tif_path=tif_path, approved_plan=approved_plan,
    )