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
import json
import logging

from django.conf import settings
from django.db import transaction

from apps.foundation.geo.ref_vector import REF_MODEL_TYPES, query_ref_vector

from ...agents import get_agent
from ...models import Conversation, ConversationMessage
from ...tools import get_tools_for_agent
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
    _workflow_system_prompt,
)
from . import rag
from .orchestrate import (
    _lead_workflow_steps,
    _orchestrator_chat,
    _orchestrator_model,
    execute_plan,
    generate_unified_reply,
    lead_decide,
    param_gate,
    run_main_loop,
    query_workflow_executor,
    resume_workflow_executor,
    start_workflow_executor,
)
from ...util.planstate import clear_pending_plan, load_pending_plan, save_pending_plan

logger = logging.getLogger(__name__)

_AGENT = "lead"
MAX_ROUNDS = 3

# WorkflowTool 直属工具名（docs/WorkflowTool工作流工具方案.md §6；cancel_workflow 复用 /cancel）
_WORKFLOW_TOOL_NAMES = ("start_workflow", "query_workflow", "resume_workflow")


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
            approved_workflow=None, cancel_check=None):
        """Lead 对话入口：lead_decide → 分发 → parse（计划循环+参数门+主循环）。

        - approved_plan：用户确认的委派计划，提供后跳过 lead_decide 直接 parse；
        - approved_workflow：用户确认的**固定流水线**（含 workflow_id/inputs，前端在
          收到 `mode="plan_workflow"` 计划后带此重发）→ 真正启动工作流（R1 §1.3）；
        - 待确认计划存在且本轮非确认 → 不启动，Lead 依用户说法修订计划（R1 §1.3）；
        - 返回 dict（含 conversation_id/context_percent/notices 等），语义同旧 run_parse。
        """
        context = _classify_context(conversation_id)
        cancel_check = cancel_check or (lambda: cancel.check(conversation_id, agent=_AGENT))

        # R1 批准固定流水线：确认后真正启动（复用 _persist_workflow 落 run_id）
        if approved_workflow:
            launched = self._try_approved_launch(
                message, conversation_id, approved_workflow, cancel_check=cancel_check,
            )
            if launched is not None:
                return launched
            # workflow_id 为空 → 确认「按通用编排执行」：清挂起计划，回落常规编排
            clear_pending_plan(conversation_id) if conversation_id else None
            if not conversation_id:
                conversation_id = Conversation.objects.create(agent=_AGENT).id
            cancel.clear(conversation_id, agent=_AGENT)
            intent, notice = "parse", None
            decision = {"intent": "parse", "awaiting_approval": False}
        elif load_pending_plan(conversation_id) if conversation_id else None:
            # R1 修订固定流水线：有待确认计划且本轮非确认 → 不启动，Lead 依修改意见修订
            return self._revise_workflow_plan(
                message, conversation_id,
                load_pending_plan(conversation_id), tif_path,
                cancel_check=cancel_check,
            )
        elif approved_plan:
            intent, notice, decision = "parse", None, None
        else:
            # WorkflowTool 分支（§6/§7）：模型判定匹配已知流水线 → 产出**计划提案**
            # （mode="plan_workflow"，不启动）；未匹配（返回 None）→ 回退常规编排
            wf_result = self._try_workflow(
                message, conversation_id, tif_path,
                cancel_check=cancel_check,
            )
            if wf_result is not None:
                return wf_result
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

    # ---------------- WorkflowTool 分支（docs/WorkflowTool工作流工具方案.md §5 ①-②）----------------
    def _try_workflow(self, message, conversation_id, tif_path, cancel_check=None):
        """模型判定匹配已知流水线 → 产出**计划提案**（mode="plan_workflow"，不启动）。

        R1（固定流水线计划先行 §1.2）：
        - 工具循环（≤ WORKFLOW_MAX_STEPS）：start/query/resume 三工具；
        - 模型调 start_workflow 时**不真正启动、不登记 journal**，仅本地校验 inputs 并记录
          提案（workflow_id+inputs）；
        - 循环收敛且提案非空 → 组装计划文案 + 节点 steps，`save_pending_plan` 登记待确认计划，
          `_persist_workflow` 落 mode="plan_workflow"（**无 run_id**），前端据此等确认/修改，
          绝不静默启动；批准经 `approved_workflow`（`_start_approved_workflow`）才真正启动；
        - 模型未调 start_workflow / 提案为空 → 返回 None（Lead 回退常规编排，多一轮 LLM
          换取匹配判定准确）。
        """
        from apps.agent.workflow import get_workflow, workflow_catalog
        from apps.agent.workflow.compiler import validate_inputs

        if not getattr(settings, "WORKFLOW_ENABLED", True):
            logger.info("workflow 分支跳过：WORKFLOW_ENABLED=false，回退常规编排")
            return None
        if not getattr(settings, "LLM_BASE_URL", ""):
            # LLM 未配置（测试环境）：workflow 分支为 no-op，直接回退常规编排
            logger.info("workflow 分支跳过：LLM_BASE_URL 未配置，回退常规编排")
            return None
        catalog = workflow_catalog()
        if not catalog:
            logger.info("workflow 分支跳过：workflow_catalog 为空，回退常规编排")
            return None
        if not conversation_id:
            conversation_id = Conversation.objects.create(agent=_AGENT).id
        cancel.clear(conversation_id, agent=_AGENT)

        tools = [
            t.spec() for t in get_tools_for_agent(_AGENT)
            if t.name in _WORKFLOW_TOOL_NAMES
        ]
        if not tools:
            logger.info("workflow 分支跳过：lead 未装配 workflow 工具，回退常规编排")
            return None

        cancel_check = cancel_check or (lambda: cancel.check(conversation_id, agent=_AGENT))
        messages = [
            {"role": "system", "content": _workflow_system_prompt(catalog)},
            {"role": "user", "content": message},
        ]
        max_steps = int(getattr(settings, "WORKFLOW_MAX_STEPS", 2) or 2)
        wf_ctx = {"conversation_id": conversation_id, "tif_path": tif_path}
        proposal = None  # (workflow_id, inputs) —— 待确认计划，非 run_id
        text = None

        try:
            for step in range(1, max_steps + 1):
                if cancel_check is not None and cancel_check():
                    raise LlmCancelled("用户已停止本轮对话")
                msg = chat_completion(messages, tools=tools, tool_choice="auto",
                                      model=_orchestrator_model(),
                                      cancel_check=cancel_check)
                tool_calls = msg.get("tool_calls") or []
                if not tool_calls:
                    if proposal is None:
                        # 模型未选择流水线（最常见：需求与唯一流水线不匹配 → 规则 3 不调工具）
                        logger.info(
                            "workflow 分支：模型未调用 start_workflow，回退常规编排（model=%s）",
                            _orchestrator_model(),
                        )
                        return None  # 模型未选择流水线 → 回退常规流程
                    text = (msg.get("content") or "").strip() or None
                    break
                for tc in tool_calls:
                    name = (tc.get("function") or {}).get("name", "")
                    try:
                        args = json.loads((tc.get("function") or {}).get("arguments") or "{}")
                    except json.JSONDecodeError:
                        args = {}
                    messages.append(self._assistant(tc))
                    if name == "start_workflow":
                        # R1：仅校验 + 记提案，不启动（批准经 approved_workflow 才真正启动）
                        group_id = args.get("workflow_id")
                        spec = get_workflow(group_id)
                        if spec is None:
                            out = {"error": f"未知工作流 {group_id}"}
                        else:
                            err = validate_inputs(spec.get("input_schema"), args.get("inputs") or {})
                            if err:
                                logger.warning(
                                    "workflow 分支：start_workflow 参数校验失败（%s），回灌模型补全",
                                    err,
                                )
                                out = {"error": f"工作流参数校验失败：{err}"}
                            else:
                                proposal = (group_id, dict(args.get("inputs") or {}))
                                out = {"ok": True, "message": "已登记流水线计划，等待用户确认后启动（不立即执行）"}
                    elif name == "query_workflow":
                        out = query_workflow_executor(args, wf_ctx)
                    elif name == "resume_workflow":
                        out = resume_workflow_executor(args, wf_ctx)
                    else:
                        out = {"error": f"未知工作流工具 {name}"}
                    messages.append(self._tool_result(tc, json.dumps(out, ensure_ascii=False)))
        except LlmCancelled:
            raise
        except Exception as exc:  # noqa: BLE001 —— workflow 分支不可用（LLM 失败等）→ 回退常规编排
            logger.warning("workflow 分支不可用，回退常规编排: %s", exc)
            return None

        if proposal is None:
            logger.info("workflow 分支：%s 轮工具循环后无提案（未调 start_workflow 或校验未过），回退常规编排", max_steps)
            return None
        workflow_id, inputs = proposal
        spec = get_workflow(workflow_id)
        # 计划卡 steps：优先节点 label（中文展示名），缺省回退 agent 名/模块名
        steps = [
            {
                "node": n.id,
                "label": (getattr(n, "label", None)
                          or getattr(n, "agent", None)
                          or getattr(n, "module", None)
                          or n.id),
            }
            for n in (spec or {}).get("nodes") or []
        ]
        plan_text = (text or "").strip() or (
            f"将按固定流水线「{workflow_id}」执行：{' → '.join(s['label'] for s in steps) or workflow_id}"
        )
        # 方案一：计划卡第一步返回 llm_param 提取的模块与参数（不阻断计划生成）
        extracted = self._plan_param_extract(
            message, (inputs or {}).get("module"), None, None,
            conversation_id, tif_path, cancel_check,
        )
        wf_inputs = dict(inputs or {})
        if extracted.get("module"):
            wf_inputs["module"] = extracted["module"]
        data = {
            "mode": "plan_workflow",
            "workflow_id": workflow_id,
            "inputs": wf_inputs,
            "plan": plan_text,
            "steps": steps,
            "awaiting_approval": True,
            "conversation_id": conversation_id,
            "module": extracted.get("module"),
            "params": extracted.get("params") or {},
            "confidence": extracted.get("confidence"),
            "region": extracted.get("region"),
            "missing_fields": extracted.get("missing_fields") or [],
            "errors": extracted.get("errors"),
        }
        save_pending_plan(conversation_id, {
            "workflow_id": workflow_id, "inputs": wf_inputs,
            "plan": plan_text, "steps": steps,
            "module": extracted.get("module"), "params": extracted.get("params") or {},
        })
        return self._persist_workflow(conversation_id, message, plan_text, data, cancel_check)

    def _persist_workflow(self, conversation_id, message, text, data, cancel_check):
        """workflow 启动结果的持久化（user + assistant 消息，data 含 run_id）。

        与 _run_persistent 同构：会话收养（agent=lead）、用户消息、assistant 消息、
        自动摘要、context_percent。状态保持 active（执行经 /stream 再转 executing/done）。
        """
        cancel_check = cancel_check or (lambda: cancel.check(conversation_id, agent=_AGENT))
        with transaction.atomic():
            convo = Conversation.objects.select_for_update().get(pk=conversation_id)
            if convo.agent != _AGENT:
                convo.agent = _AGENT
                convo.save(update_fields=["agent", "updated_at"])
            # R1：待确认流水线计划 → 状态置 planning（批准启动 /stream 时再转 executing）
            if data.get("mode") == "plan_workflow" and not data.get("run_id"):
                if convo.status != "planning":
                    convo.status = "planning"
                    convo.save(update_fields=["status", "updated_at"])
            user_content = build_user_content(message, None)
            ConversationMessage.objects.create(
                conversation=convo, role="user",
                content=user_content, token_count=estimate_tokens(user_content),
            )
            asst_msg = ConversationMessage.objects.create(
                conversation=convo, role="assistant",
                content=text, data=_persist_sanitized(data),
                token_count=estimate_tokens(text),
            )
            if not convo.title:
                convo.title = user_content[:30]
            if cancel_check is not None and cancel_check():
                raise LlmCancelled("用户已停止本轮对话")
            sm = maybe_auto_summarize(convo, "")
            ctx_percent = (
                sm["context_percent"] if sm["triggered"] else convo.context_percent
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
        if sm.get("failed"):
            result["notices"] = [sm.get("error", "上下文自动压缩失败")]
        return result

    # ---------------- R1 计划先行：批准启动 / 修订计划（scheme §1.3）----------------
    def _try_approved_launch(self, message, conversation_id, approved_workflow,
                             cancel_check=None):
        """确认固定流水线后尝试启动。workflow_id 为空 → 确认「按通用编排」返回 None；
        否则真正启动返回 launch 结果 dict。"""
        approved = approved_workflow or {}
        if not approved.get("workflow_id"):
            return None
        return self._start_approved_workflow(
            message, conversation_id, approved, cancel_check=cancel_check,
        )

    def _start_approved_workflow(self, message, conversation_id, approved_workflow,
                                 cancel_check=None):
        """用户确认固定流水线计划（approved_workflow 含 workflow_id/inputs）→ 真正启动。

        复用 start_workflow_executor（登记 journal）+ `_persist_workflow`（落 run_id）；
        前端拿到 run_id 后自动调 /stream 执行。inputs 缺失时从挂起计划补齐并按确认启动；
        启动成功 `clear_pending_plan`。
        """
        if not conversation_id:
            conversation_id = Conversation.objects.create(agent=_AGENT).id
        cancel.clear(conversation_id, agent=_AGENT)

        pending = load_pending_plan(conversation_id) or {}
        approved = approved_workflow or {}
        workflow_id = approved.get("workflow_id") or pending.get("workflow_id")
        inputs = dict(approved.get("inputs") or pending.get("inputs") or {})
        wf_ctx = {"conversation_id": conversation_id, "tif_path": None}
        result = start_workflow_executor(
            {"workflow_id": workflow_id, "inputs": inputs}, wf_ctx,
        )
        if result.get("error"):
            clear_pending_plan(conversation_id)
            return {
                "mode": "parse",
                "reply": f"流水线启动失败：{result['error']}",
                "error": result["error"],
                "conversation_id": conversation_id,
            }
        clear_pending_plan(conversation_id)
        text = f"已确认并启动工作流「{result['workflow_id']}」，正在执行中，稍后为您汇报结果。"
        data = {
            "mode": "workflow",
            "run_id": result["run_id"],
            "workflow_id": result["workflow_id"],
            "status": result.get("status") or "queued",
            "conversation_id": conversation_id,
        }
        return self._persist_workflow(conversation_id, message, text, data, cancel_check)

    def _revise_workflow_plan(self, message, conversation_id, pending, tif_path,
                              cancel_check=None):
        """用户对待确认计划提出修改 → **不启动**，Lead 依意见修订计划后再呈现等待确认。

        与固定流水线节点无法对应 → 计划 steps 置空 + plan 明示「按通用编排执行」，仍待确认；
        确认后走既有通用 _parse/run_main_loop（不启动流水线）。修订结果 `save_pending_plan`
        覆盖原计划。
        """
        if not conversation_id:
            conversation_id = Conversation.objects.create(agent=_AGENT).id
        cancel.clear(conversation_id, agent=_AGENT)

        revised = self._revise_plan_llm(message, pending, cancel_check)
        matched = bool(revised.get("matched"))
        wf_id = revised.get("workflow_id") if matched else None
        inputs = {**(pending.get("inputs") or {}), **(revised.get("inputs") or {})}
        steps = list(revised.get("steps") or []) if matched else []
        base_plan = (revised.get("plan") or pending.get("plan") or "").strip()
        plan_text = (
            "按您的最新意见修订计划，需您确认后启动。\n" if matched
            else "当前固定流水线无法匹配您的修改要求，确认后将按通用编排执行。\n"
        ) + base_plan
        data = {
            "mode": "plan_workflow",
            "workflow_id": wf_id,
            "inputs": inputs,
            "plan": plan_text,
            "steps": steps,
            "awaiting_approval": True,
            "revised": True,
            "conversation_id": conversation_id,
        }
        save_pending_plan(conversation_id, {
            "workflow_id": wf_id, "inputs": inputs,
            "plan": plan_text, "steps": steps,
        })
        return self._persist_workflow(conversation_id, message, plan_text, data, cancel_check)

    def _revise_plan_llm(self, message, pending, cancel_check):
        """LLM 修订固定流水线计划：喂待确认计划 + 用户修改意见，输出修订后
        {matched, workflow_id?, inputs?, plan?, steps?}。LLM 失败回退原计划（仍待确认）。"""
        from apps.agent.workflow import workflow_catalog

        catalog = workflow_catalog()
        wf_lines = "\n".join(
            f"- {w['id']}：{w['name']}——{w.get('description') or ''}"
            for w in catalog
        )
        system = (
            "你是遥感影像平台的流水线编排器（Lead）。现在有一份**待确认的固定流水线计划**"
            "，用户提出了修改意见。请判断：修改后的需求是否仍能匹配一条标准流水线？\n"
            "可用固定流水线：\n" + (wf_lines or "（当前无可用固定流水线）") + "\n\n"
            "只输出 JSON：{\"matched\": true/false, \"workflow_id\": \"匹配的流水线 id，"
            "无法匹配则为 null\", \"inputs\": {修订后的关键输入}，\"plan\": \"一句话计划描述\"，"
            "\"steps\": [节点简述]}\n"
            "规则：用户要求与任何固定流水线的节点都无法对应时 matched=false、workflow_id=null，"
            "并在 plan 里说明需按通用编排执行。"
        )
        user = (
            f"待确认计划：\n{pending.get('plan')}\n"
            f"工作流：{pending.get('workflow_id')}\n"
            f"输入：{json.dumps(pending.get('inputs') or {}, ensure_ascii=False)}\n\n"
            f"用户修改意见：{message}"
        )
        raw = _orchestrator_chat(
            [{"role": "system", "content": system}, {"role": "user", "content": user}],
            cancel_check=cancel_check,
        )
        data = self._parse_json(raw)
        if not isinstance(data, dict) or "matched" not in data:
            logger.warning("Lead 计划修订 LLM 解析失败，回退原计划待确认")
            return {
                "matched": True,
                "workflow_id": pending.get("workflow_id"),
                "inputs": pending.get("inputs"),
                "plan": pending.get("plan"),
                "steps": pending.get("steps"),
            }
        return {
            "matched": bool(data.get("matched")),
            "workflow_id": data.get("workflow_id"),
            "inputs": data.get("inputs") if isinstance(data.get("inputs"), dict) else {},
            "plan": data.get("plan") or "",
            "steps": data.get("steps") if isinstance(data.get("steps"), list) else [],
        }

    @staticmethod
    def _parse_json(raw):
        """宽松解析模型 JSON（剥代码块/取首对大括号）；失败返回 None。"""
        if not raw:
            return None
        text = raw.strip()
        if text.startswith("```"):
            text = text.strip("`").lstrip("json").strip()
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            pass
        try:
            start = text.find("{")
            end = text.rfind("}")
            if start != -1 and end > start:
                return json.loads(text[start:end + 1])
        except json.JSONDecodeError:
            pass
        return None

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
            elif intent == "report_qa":
                data, text = self._report_qa(convo, message, cancel_check)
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
            if cancel_check is not None and cancel_check():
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

    # ---------------- report_qa：报告结果交互追问（plan §13.7） ----------------
    _VISUAL_KEYWORDS = ("图", "红色", "绿色", "蓝色", "这块", "区域", "显示", "轮廓", "边界", "上面")

    def _report_qa(self, convo, message, cancel_check):
        """针对已完成任务的结果/报告做交互问答（文本/视觉分流）。

        1. 定位目标任务：最近一条 assistant 消息 data 里的 task_id（lead_direct 建任务）；
           未找到 → 提示用户先执行任务。
        2. 打包上下文：result_data['report'] + 统计（load_task_statistics）+ review_data。
        3. 文本/视觉分流：消息含视觉关键词 → render_overlay_polygon(≤512px) + vision_chat
           描述注入证据；否则纯文本。VLM 失败 → 降级纯文本路径（绝不阻断）。
        返回 (data, text)。
        """
        from apps.agent.tools.review_tools import load_task_statistics
        from apps.foundation.models import TaskResult

        task_id = self._latest_task_id(convo)
        if task_id is None:
            text = "请先执行一个算法任务，我再针对它的结果/报告回答你的追问。"
            return {"mode": "report_qa", "task_id": None}, text

        try:
            task = TaskResult.objects.get(id=task_id)
        except TaskResult.DoesNotExist:
            text = f"任务 {task_id} 不存在或已被清理。"
            return {"mode": "report_qa", "task_id": task_id}, text

        report = (task.result_data or {}).get("report")
        stats = load_task_statistics(task)
        review = task.review_data or {}

        # 视觉分流：仅当你明确的视觉诉求（图中/某区域/颜色）且该任务有输入 TIF 可渲染
        visual_desc = None
        if any(k in message for k in self._VISUAL_KEYWORDS):
            visual_desc = self._result_visual_desc(task, cancel_check)

        system_prompt = (
            "你是遥感影像处理结果的答疑助手。用户针对一项已完成任务的报告/结果提问。"
            "请基于下方提供的报告、统计、审核结论与（可选）图片视觉描述，用中文简洁、准确地回答；"
            "只依据素材中客观存在的事实，不编造数值或结论；素材不足就说'数据不足以判断'。"
        )
        from ..report import prompts as report_prompts

        user_parts = [f"用户追问：{message}"]
        if isinstance(report, dict):
            user_parts.append("【报告】\n" + report_prompts._compact_report(report))
        user_parts.append("【统计】\n" + (report_prompts._fmt_stats(stats) or "无"))
        if review:
            user_parts.append(
                "【审核】verdict=" + str(review.get("verdict", "未知"))
                + "；conclusion=" + str(review.get("conclusion") or "无")
                + "；reason=" + str(review.get("reason") or "无")
            )
        user_parts.append("【视觉描述】" + (visual_desc or "（未提供/不适用）"))
        ctx = build_context(convo, system_prompt)
        messages = ctx["messages"] + [
            {"role": "user", "content": "\n".join(user_parts)},
        ]
        msg = chat_completion(
            messages,
            temperature=0.3,
            max_tokens=int(getattr(settings, "REPORT_QA_MAX_TOKENS", 2048)),
            cancel_check=cancel_check,
        )
        text = (msg.get("content") or "（未能生成回答）") if isinstance(msg, dict) else "（未能生成回答）"
        return {
            "mode": "report_qa",
            "task_id": task_id,
            "module": task.module,
            "report": report,
            "visual_desc": visual_desc,
        }, text

    def _latest_task_id(self, convo):
        """从会话最近 assistant 消息 data 提取最近建的任务 id（lead_direct 优先）。"""
        try:
            msgs = (
                ConversationMessage.objects.filter(
                    conversation=convo, role="assistant",
                ).order_by("-created_at", "-id")[:20]
            )
        except Exception:  # noqa: BLE001 —— 查询失败按无任务处理（防御）
            return None
        for m in msgs:
            data = m.data or {}
            if not isinstance(data, dict):
                continue
            for d in data.get("lead_direct") or []:
                if isinstance(d, dict) and d.get("task_id"):
                    return d["task_id"]
            if data.get("task_id"):
                return data["task_id"]
        return None

    def _result_visual_desc(self, task, cancel_check):
        """结果渲染图（≤512px，原图+面叠加）→ VLM 描述；失败/无 TIF → None（降级文本路径）。"""
        if not getattr(settings, "REPORT_VLM_ENABLED", True):
            return None
        from apps.agent.tools.review_tools import _first_tif, _load_result_polygons
        from apps.agent.util.vision import vision_chat
        from apps.foundation.geo.raster import render_overlay_polygon, render_thumbnail

        tif_path = _first_tif(task.input_files)
        if not tif_path:
            return None
        polygons = _load_result_polygons(task.result_files)
        try:
            jpeg = (
                render_overlay_polygon(tif_path, polygons, max_dim=512)
                if polygons else render_thumbnail(tif_path, max_dim=512)
            )
        except Exception:  # noqa: BLE001
            jpeg = None
        if not jpeg:
            return None
        import base64

        messages = [
            {"role": "system", "content": "用 2~4 句中文客观描述遥感结果图中呈现的空间特征与可疑区域。"},
            {"role": "user", "content": [
                {"type": "text", "text": "请描述这张结果图。"},
                {"type": "image_url",
                 "image_url": {"url": f"data:image/jpeg;base64,{base64.b64encode(jpeg).decode()}"}},
            ]},
        ]
        try:
            out = vision_chat(messages, cancel_check=cancel_check)
            content = (out.get("content") or "") if isinstance(out, dict) else ""
            return content.strip() or None
        except Exception:  # noqa: BLE001 —— VLM 失败降级纯文本
            return None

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
    def _plan_param_extract(self, message, module, prev_module, prev_params,
                            conversation_id, tif_path, cancel_check):
        """生成计划卡前先跑 llm_param 提取模块与参数（方案一，计划第一步展示参数）。

        纯展示/参考用途：任何失败都不阻断计划生成，回退空参数。执行阶段仍按既有
        逻辑各自重提取（/stream 的 _establish_context / pipeline parse 节点）。
        """
        try:
            return extract_single_shot(
                message, module=module, prev_module=prev_module, prev_params=prev_params,
                conversation_id=conversation_id, tif_path=tif_path, cancel_check=cancel_check,
            )
        except LlmCancelled:
            raise
        except Exception as exc:  # noqa: BLE001 —— 提取失败仅计划卡少参数，不阻断
            logger.warning("计划卡参数预提取失败（不影响计划生成）: %s", exc)
            return {"module": module, "params": {}, "confidence": None}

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
            # 方案一：计划卡第一步即返回 llm_param 提取的模块与参数（不阻断计划生成）。
            # **先提取确定 plan_module**，steps/workflow/plan 全部基于同一 module 生成
            #（防「steps 按旧模块生成、workflow 按 plan_module 裁剪」的不一致）。
            extracted = self._plan_param_extract(
                message, module, prev_module, prev_params, convo.id, tif_path, cancel_check,
            )
            plan_module = extracted.get("module") or module
            # F2：decision 未给出委派 steps 时（模型判定无可委派子 agent），仍给
            # 兜底通用编排计划待确认——run_main_loop 在有 TIF 时恒委派 planner+vlm_vector。
            # steps 为空数组表示「确认后按通用编排执行」（前端按钮提示「确认执行」）。
            steps = [s for s in (decision.get("steps") or []) if isinstance(s, dict)]
            if not steps:
                # 兜底委派按模块 profile：全幅无参照模块（est_ph 等）→ 空 steps（Lead 直属 execute）
                from ..llm_param.schemas import module_workflow_profile as _profile
                _d = _profile(plan_module).get("delegates") or []
                steps = []
                for _a in _d:
                    if _a == "planner":
                        steps.append({"agent": "planner", "task": "影像参数规划"})
                    elif _a == "vlm_vector":
                        steps.append({"agent": "vlm_vector", "task": "参照矢量面精修"})
            plan = decision.get("plan")
            if not plan:
                # 兜底文案与 steps/workflow 一致：无 delegates 的模块不再宣称「参数规划/矢量精修」
                if steps:
                    plan = ("完整工作流：" + " → ".join(s.get("task") or s.get("agent") for s in steps)
                            + " → 执行算法任务（产出结果）→ 自动审核与反馈 → 可生成报告")
                else:
                    plan = "完整工作流：解析参数 → 执行算法任务（产出结果）→ 自动审核与反馈 → 可生成报告"
            data = {
                "mode": "plan",
                "plan": plan,
                "steps": steps,
                "workflow": _lead_workflow_steps(plan_module),
                "awaiting_approval": True,
                "module": extracted.get("module"),
                "params": extracted.get("params") or {},
                "confidence": extracted.get("confidence"),
                "region": extracted.get("region"),
                "missing_fields": extracted.get("missing_fields") or [],
                "errors": extracted.get("errors"),
            }
            return data, plan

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

        # 门控未通过（§12.5「不通过不执行」）：绝不把无效参数带进执行链，
        # 把缺失/错误回给用户，等待补参后重新发起。
        if not gate.get("resolved", True):
            # 合并提取阶段与门控的错误（保留提取阶段的 _message 提示）
            errs = dict(extracted.get("errors") or {})
            for k, v in (gate.get("errors") or {}).items():
                errs[k] = v
            missing = list(dict.fromkeys(
                list(extracted.get("missing_fields") or []) + list(gate.get("missing_fields") or [])
            ))
            err_desc = "；".join(f"{k}: {', '.join(map(str, v))}" for k, v in errs.items()) if isinstance(errs, dict) else str(errs)
            if missing:
                err_desc = (err_desc + "；" if err_desc else "") + "缺少必填参数: " + ", ".join(missing)
            reply = (
                f"参数未通过执行前审核门（模块：{module or '未识别'}），本次未执行算法。"
                + (f"问题：{err_desc}。" if err_desc else "")
                + "请补充或修正参数后重新提交。"
            )
            data = {
                "mode": "parse",
                "module": module,
                "params": params,
                "confidence": extracted.get("confidence"),
                "missing_fields": missing,
                "errors": errs,
                "region": extracted.get("region"),
                "agent_trace": [],
                "loop_history": [],
                "converge": {"precise": False, "reason": "参数审核门未通过，未执行"},
                "degradations": [],
                "lead_direct": [],
                "reply": reply,
            }
            convo.status = Conversation.Status.DONE
            convo.save(update_fields=["status", "updated_at"])
            return data, reply

        orchestrate_ctx = {
            "conversation_id": convo.id,
            "tif_path": tif_path,
            "module": module,
            "params": params,
            "region": extracted.get("region"),
            # §3.1 planner 感知用户原始需求
            "message": message,
            "intent_text": message,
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
                   tif_path=None, approved_plan=None, approved_workflow=None):
    """对外入口（模块级，兼容旧调用）：委派给 Lead 主智能体单例。"""
    return get_agent("lead").run(
        message, history=history, module=module, files=files,
        conversation_id=conversation_id, tif_path=tif_path, approved_plan=approved_plan,
        approved_workflow=approved_workflow,
    )