"""执行引擎（docs/WorkflowTool工作流工具方案.md §5/§6）：链式 + 变量域 + 缓存 + 事件。

`run_workflow(workflow, run_id, conversation_id, inputs, *, ctx, event_sink,
confirm_factory, cancel_check, resume_steps)`：

- 顺序执行节点，节点输出写入 `vars[node_id]`，下游经模板引用
  （`{"ref_agent": node_id}` 整节点 / `{"var": "node.field"}` 点路径）；
- 每步：cancel_check → 条件判定（if）→ 模板解析 → 步骤哈希 → **resume 缓存命中
  判定**（同 id+hash 且结果在 journal → 复用，发 cache_hit 事件）→ 执行
  （agent 委派 / task 建任务 / confirm 弹窗 / review 审核 / report 报告）→ 结果落
  journal → 写 vars → 发事件；
- 确认点：confirm_factory 注入每步（vlm_vector/planner 的 request_user_confirm 挂起，
  经 SSE agent_confirm_request 上行复用 confirm.py）；
- **confirm 缓存语义**：fresh 运行（resume_steps 为空）confirm 节点**必执行**
  （每次执行都要用户确认）；仅 resume（断连恢复）时复用已答结果防重复弹窗；
- 取消：每步 cancel_check（scope=round+loop），LlmCancelled 上抛不被吞；
- 失败熔断：单步异常 → 该步 status=degraded 记 trace + degradations，**继续后续步骤**
  （与 delegate_to_agent_executor 语义一致），LlmCancelled 除外。

分层合规（方案 §2）：runtime 可调 tools/、util/、apps/foundation/、agents 注册表；
委派执行复用 `agents.lead.orchestrate.delegate_to_agent_executor`（构造注入的同一条
executor 链路），llm_param 单轮提取直接调 `extract_single_shot`（§12.2 收编形态）。
"""
import json
import logging

from django.conf import settings

from apps.agent.util.llm_client import LlmCancelled

from . import journal, states
from . import taskwait
from .nodes import (
    NODE_TYPE_AGENT,
    NODE_TYPE_CONFIRM,
    NODE_TYPE_DECISION,
    NODE_TYPE_REPORT,
    NODE_TYPE_REVIEW,
    NODE_TYPE_TASK,
    REF_AGENT_KEY,
    VAR_KEY,
)

logger = logging.getLogger(__name__)

def _module_outlinable(module) -> bool:
    """模块是否可目视勾画面（outlines 知识卡 outlinable，缺省 True）。"""
    try:
        from apps.foundation.geo.outlines import module_outlinable

        return module_outlinable(module)
    except Exception:  # noqa: BLE001 —— 知识卡不可用按可勾画处理（不误跳过）
        return True


# ---------------- 模板解析 / 条件判定 ----------------
def resolve_refs(value, vars):
    """模板解析：{"ref_agent": node_id} → vars[node_id]；{"var": "a.b"} → 点路径；
    其它 dict/list 递归；普通值原样返回。缺失引用返回 None（下游自行熔断）。
    """
    if isinstance(value, dict):
        if set(value.keys()) == {REF_AGENT_KEY}:
            return vars.get(value[REF_AGENT_KEY])
        if set(value.keys()) == {VAR_KEY}:
            return _lookup(vars, value[VAR_KEY])
        return {k: resolve_refs(v, vars) for k, v in value.items()}
    if isinstance(value, list):
        return [resolve_refs(v, vars) for v in value]
    return value


def _lookup(root, path):
    """dotted path 查找；任一段缺失返回 None（不抛）。"""
    cur = root
    for part in str(path or "").split("."):
        if not part:
            return None
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
    return cur


def eval_condition(expr, vars) -> bool:
    """条件表达式（v1 极简）：dotted path 真值；"!expr" 取反。

    `vars` 根含 inputs / 各节点输出 / _ctx；表达式先按根查找，未命中回退
    `inputs.<expr>`（兼容方案 §3 示意 "params.refine_enabled" 风格）。
    """
    if not expr:
        return True
    expr = str(expr).strip()
    negate = False
    if expr.startswith("!"):
        negate = True
        expr = expr[1:].strip()
    val = _lookup(vars, expr)
    if val is None:
        val = _lookup(vars, f"inputs.{expr}")
    ok = bool(val)
    return (not ok) if negate else ok


# ---------------- 主入口 ----------------
def run_workflow(workflow, run_id, conversation_id, inputs, *, ctx=None,
                 event_sink=None, confirm_factory=None, cancel_check=None,
                 resume_steps=None, cache_enabled=None):
    """顺序执行 workflow 全部节点，返回 {"agent_trace", "degradations", "vars"}。

    - resume_steps：journal 既有步骤记录 [{id, hash, status}]——同 id+hash 且结果
      存在 → cache hit（复用结果，不发子 agent 调用）；
    - cache_enabled：None 时取 settings.WORKFLOW_CACHE_ENABLED；
    - confirm 节点缓存：仅 resume（resume_steps 非空）时允许复用已答结果，fresh
      运行必执行（每次执行都要用户确认）。
    - 事件（event_sink(ev, payload)）：agent_started / agent_finished（含 cache_hit）
      / agent_trace（含 index，供 execstate 游标对位）。
    """
    cache_enabled = (
        getattr(settings, "WORKFLOW_CACHE_ENABLED", True)
        if cache_enabled is None else bool(cache_enabled)
    )
    inputs = dict(inputs or {})
    # refine_enabled 缺省 true：带 TIF 且用户未明确关闭时启用参照面精修
    # （模块无参照矢量时由 vlm_vector 守卫跳过，非精修模块不误跑）。
    if inputs.get("refine_enabled") is None and (ctx or {}).get("tif_path"):
        inputs["refine_enabled"] = True
    vars = {
        "inputs": inputs,
        "_ctx": {
            "conversation_id": conversation_id,
            "tif_path": (ctx or {}).get("tif_path"),
        },
    }
    trace: list = []
    degradations: list = []
    prior = {
        s.get("id"): s
        for s in (resume_steps or []) if isinstance(s, dict) and s.get("id")
    }
    is_resume = bool(prior)

    nodes = list((workflow or {}).get("nodes") or [])
    nodes_by_id = {
        node.id if hasattr(node, "id") else node.get("id"): node
        for node in nodes
    }

    # ---- Lead 决策门运行态 ----
    gate_enabled = bool(getattr(settings, "WORKFLOW_LEAD_GATE_ENABLED", True))
    retry_budget = max(0, int(getattr(settings, "WORKFLOW_LEAD_GATE_MAX_LOOPS", 3)))
    gate_used: dict = {}                 # 每个决策门已用回退次数 {node_id: count}
    pending_feedback: dict = {}          # 回退目标节点 id → {feedback, params_delta}（下次运行注入）
    # 用户「最后机会重跑」授权标记：Lead 自动重跑预算耗尽后转用户弹窗，用户授权
    # 的一次性重跑（不消耗自动预算）置 True；重跑后 Lead 仍判 retry 时不再重复弹窗
    # （防无限弹窗），直接接受当前结果继续（报告跟随最终被接受的任务）。
    user_final_rerun_used = False

    index = 0
    while index < len(nodes):
        node = nodes[index]
        node_id = node.id if hasattr(node, "id") else node.get("id")
        label = _node_label(node)
        if cancel_check is not None and cancel_check():
            raise LlmCancelled("用户已停止工作流执行")
        if event_sink:
            event_sink("agent_started", {
                "agent": label, "task": node_id, "index": index,
            })

        if not eval_condition(_node_condition(node), vars):
            entry = {
                "index": index, "node": node_id, "agent": label,
                "status": "skipped", "error": "条件不满足，跳过", "cache_hit": False,
            }
            trace.append(entry)
            if event_sink:
                event_sink("agent_finished", {
                    "agent": label, "task": node_id, "ok": True,
                    "summary": "跳过（条件不满足）", "index": index, "cache_hit": False,
                })
            journal.update_step(run_id, node_id, status="skipped", hash=None, cache_hit=False)
            index += 1
            continue

        # ---- 决策门节点：fresh 决策（不缓存），可回退控制游标 / 转用户 / 中止 ----
        if _node_type(node) == NODE_TYPE_DECISION:
            gate_decision = _handle_decision_gate(
                node, vars, index, label, run_id=run_id, ctx=ctx,
                trace=trace, event_sink=event_sink,
                cancel_check=cancel_check, confirm_factory=confirm_factory,
                gate_enabled=gate_enabled,
                retry_budget=retry_budget, gate_used=gate_used,
            )
            action = gate_decision.get("action", "continue")
            if action == "retry":
                target = gate_decision.get("target")
                t_idx = _node_index_of(nodes, target)
                budget_ok = (
                    retry_budget > 0
                    and gate_used.get(node_id, 0) < _gate_max_retry(node)
                )
                if t_idx >= 0 and budget_ok:
                    retry_budget -= 1
                    gate_used[node_id] = gate_used.get(node_id, 0) + 1
                    pending_feedback[target] = {
                        "feedback": gate_decision.get("feedback") or "",
                        "params_delta": gate_decision.get("params_delta") or {},
                    }
                    index = t_idx
                    continue  # 回退重跑目标节点及其后
                if t_idx < 0:
                    # 回退目标非法（工作流定义缺陷）→ 维持降级中止，不做用户弹窗
                    action = "abort"
                    gate_decision["reason"] = (
                        f"回退目标非法（{gate_decision.get('reason') or ''}）"
                    )
                elif user_final_rerun_used:
                    # 用户已授权过最后一次重跑且 Lead 仍判重跑：不再重复弹窗
                    # （防无限弹窗死循环），直接接受当前结果继续
                    # （报告跟随最终被接受的任务）。
                    action = "continue"
                    _accept_task_reviewed(_lookup(vars, "execute.task_id"))
                    gate_decision["reason"] = (
                        "Lead 仍判重跑但用户最后机会已用过，接受当前结果"
                    )
                else:
                    # ── Lead 自动重跑预算耗尽：不再静默卡停，转用户弹窗定夺 ──
                    # 用户二选一：接受当前结果（置 REVIEWED，报告节点继续生成）/
                    # 按 Lead 建议再重跑一次（仅此最后机会，不消耗自动预算；
                    # 重跑后无论结果如何均被接受，绝不无限弹窗/无限重跑）。
                    user_question = (
                        f"Lead 决策门自动重跑预算已耗尽（{_gate_max_retry(node)} 次）。"
                        f"Lead 建议：{gate_decision.get('reason') or '按建议修正参数重跑'}。"
                        "请选择：接受当前结果直接生成报告；或按 Lead 建议再重跑一次"
                        "（仅此最后一次机会，重跑后无论结果如何都将被接受）。"
                    )
                    user_options = [
                        "接受当前结果，继续生成报告",
                        "按 Lead 建议重跑一次（最后机会）",
                    ]
                    user_res = _budget_exhaust_user_resolve(
                        node_id, user_question, user_options, gate_decision,
                        confirm_factory)
                    action = user_res.get("action", "continue")
                    if action == "retry":
                        # 用户授权的一次性重跑：计入 gate_used 并标记最后机会
                        # （下次 Lead 再判重跑直接接受，绝不无限重跑）
                        user_final_rerun_used = True
                        gate_used[node_id] = gate_used.get(node_id, 0) + 1
                        pending_feedback[target] = {
                            "feedback": gate_decision.get("feedback")
                            or user_res.get("feedback") or "",
                            "params_delta": gate_decision.get("params_delta") or {},
                        }
                        index = t_idx
                        continue
                    # 用户接受当前结果（或通道缺失/异常/超时的默认接受）：置 REVIEWED
                    _accept_task_reviewed(_lookup(vars, "execute.task_id"))
            if action == "abort":
                degradations.append({
                    "node": node_id,
                    "reason": "Lead 决策门终止整体执行：" + str(
                        gate_decision.get("reason") or "无继续意义")[:300],
                    "impact": "工作流被决策门中止（转人工/终止）",
                })
                for rindex in range(index + 1, len(nodes)):
                    rnode = nodes[rindex]
                    rid = rnode.id if hasattr(rnode, "id") else rnode.get("id")
                    rentry = {"index": rindex, "node": rid, "agent": _node_label(rnode),
                              "status": "skipped", "error": "前序决策门终止，未执行",
                              "cache_hit": False}
                    trace.append(rentry)
                    if event_sink:
                        event_sink("agent_finished", {
                            "agent": rentry["agent"], "task": rid, "ok": True,
                            "summary": "跳过（决策门终止）", "index": rindex, "cache_hit": False,
                        })
                    journal.update_step(run_id, rid, status="skipped", hash=None, cache_hit=False)
                break
            index += 1
            continue

        template = _node_template(node)
        resolved = resolve_refs(template, vars)
        # Lead 回退注入的补充指令：附加到目标节点的意图字段（agent 节点）
        fb = pending_feedback.pop(node_id, None) if pending_feedback.get(node_id) else None
        if fb:
            _inject_feedback(resolved, fb)
        step_hash = journal.step_hash(_node_spec(node), resolved)

        cache_hit = False
        prior_step = prior.get(node_id)
        reusable = (
            cache_enabled
            and prior_step
            and prior_step.get("hash") == step_hash
            and prior_step.get("status") in ("done", "ok", states.DONE)
            and journal.result_exists(run_id, node_id)
        )
        if _node_type(node) == NODE_TYPE_CONFIRM:
            # fresh 运行必确认；仅 resume（断连恢复）复用已答结果防重复弹窗
            reusable = reusable and is_resume
        if reusable and not (pending_feedback.get(node_id) or fb):
            result = journal.load_result(run_id, node_id)
            cache_hit = True
            journal.append_event(run_id, {
                "event": "step_cache_hit", "node": node_id,
                "index": index, "hash": step_hash,
            })
        else:
            try:
                result = _execute_node(
                    node, resolved, ctx or {}, conversation_id,
                    run_id=run_id, vars=vars, nodes=nodes_by_id, index=index,
                    event_sink=event_sink,
                    cancel_check=cancel_check, confirm_factory=confirm_factory,
                )
            except LlmCancelled:
                raise
            except Exception as exc:  # noqa: BLE001 —— 单步异常熔断降级，继续后续步骤
                logger.warning("workflow 步骤 %s 执行异常（熔断降级）: %s", node_id, exc)
                result = {
                    "degraded": True, "error": str(exc),
                    "reason": "步骤执行异常（熔断降级）",
                }
            journal.save_result(run_id, node_id, _journal_clean(result))
            journal.update_step(run_id, node_id, status="done", hash=step_hash, cache_hit=False)

        if cache_hit:
            journal.update_step(run_id, node_id, status="done", hash=step_hash, cache_hit=True)

        vars[node_id] = result
        # 状态语义：仅显式 degraded（真实降级失败：委派失败/拒绝/建任务失败等）标红；
        # 单纯 skipped（条件不满足 / 无可确认内容 / 无参照矢量等良性跳过）为中性「已跳过」，
        # 不进入 degradations、不触发前端失败态——避免非精修模块与空结果确认被误判为故障。
        result_degraded = bool(isinstance(result, dict) and result.get("degraded"))
        result_skipped = bool(isinstance(result, dict) and result.get("skipped"))
        status = "degraded" if result_degraded else ("skipped" if result_skipped else "ok")
        if result_degraded:
            degradations.append({
                "node": node_id,
                "reason": str(
                    (result or {}).get("reason") or (result or {}).get("error")
                    or "步骤降级"
                )[:300],
                "impact": "该步骤结果不可作为最终依据（降级路径）",
            })

        summary = _node_summary(node, result)
        entry = {
            "index": index, "node": node_id, "agent": label,
            "status": status, "summary": summary, "cache_hit": cache_hit,
            **_trace_result_payload(result),
        }
        trace.append(entry)
        if event_sink:
            event_sink("agent_finished", {
                "agent": label, "task": node_id,
                "ok": not result_degraded, "summary": summary,
                "index": index, "cache_hit": cache_hit,
            })
            event_sink("agent_trace", dict(entry))
        index += 1

    return {"agent_trace": trace, "degradations": degradations, "vars": vars}


# ---------------- 节点执行 ----------------
def _execute_node(node, resolved, ctx, conversation_id, *, run_id, vars, nodes, index,
                  event_sink, cancel_check, confirm_factory):
    """按节点类型分发：task / confirm / review / report / fallback agent。（decision 由主循环处理）"""
    ntype = _node_type(node)
    if ntype == NODE_TYPE_DECISION:
        raise RuntimeError("decision 节点不应进入 _execute_node（由 run_workflow 主循环处理）")
    if ntype == NODE_TYPE_TASK:
        return _run_task_node(node, resolved, ctx, conversation_id, run_id=run_id)
    if ntype == NODE_TYPE_CONFIRM:
        return _run_confirm_node(
            node, resolved, ctx, conversation_id,
            run_id=run_id, vars=vars, nodes=nodes, index=index,
            event_sink=event_sink, cancel_check=cancel_check,
            confirm_factory=confirm_factory,
        )
    if ntype == NODE_TYPE_REVIEW:
        return _run_review_node(
            node, resolved, ctx, conversation_id, run_id=run_id, vars=vars,
            cancel_check=cancel_check,
        )
    if ntype == NODE_TYPE_REPORT:
        return _run_report_node(
            node, resolved, ctx, conversation_id, run_id=run_id, vars=vars,
        )
    return _run_agent_node(
        node, resolved, ctx, conversation_id,
        cancel_check=cancel_check, confirm_factory=confirm_factory,
        event_sink=event_sink, index=index,
    )


# ---------------- Lead 决策门（decision 节点） ----------------
def _gate_max_retry(node) -> int:
    return max(0, int(_node_attr(node, "max_retry") or 3))


def _node_index_of(nodes, target) -> int:
    """target 节点 id → 在 nodes 列表中的下标；不存在返回 -1。"""
    for i, n in enumerate(nodes or []):
        if (n.id if hasattr(n, "id") else n.get("id")) == target:
            return i
    return -1


def _inject_feedback(resolved, feedback):
    """把 Lead 回退补充指令附加到目标节点的输入。

    - agent 节点（模板含 intent_text/message 键）：feedback 文本追加到意图字段；
    - task 节点（无意图键）：params_delta（{字段: 值}）合并进 params（仅允许覆盖
      已存在的键、标量值，防注入未知字段/构造非法参数），feedback 文本落到
      `_gate_feedback` 备注（不进算法参数）。
    - feedback 支持两种格式：dict {"feedback", "params_delta"}（retry 门新协议）；
      传 str 保持旧行为（仅文本注入，agent 节点）。
    """
    if not isinstance(resolved, dict) or not feedback:
        return
    if isinstance(feedback, dict):
        fb_text = str(feedback.get("feedback") or "").strip()
        delta = feedback.get("params_delta")
        params_delta = delta if isinstance(delta, dict) else {}
    else:
        fb_text = str(feedback).strip()
        params_delta = {}
    # 1) agent 节点：意图字段文本注入（优先，保持既有行为）
    for key in ("intent_text", "message"):
        if key in resolved:
            if not fb_text:
                return
            existing = str(resolved.get(key) or "").strip()
            resolved[key] = (
                f"{existing} 补充指令：{fb_text}".strip() if existing
                else f"补充指令：{fb_text}"
            )
            return
    # 2) task 节点（无意图键）：params_delta 覆盖已存在参数键（标量值）
    if params_delta:
        params = resolved.get("params")
        if isinstance(params, dict):
            merged = dict(params)
            for k, v in params_delta.items():
                if k in merged and not isinstance(v, (dict, list)):
                    merged[k] = v
            resolved["params"] = merged
    if fb_text:
        resolved["_gate_feedback"] = fb_text


def _decision_source_summary(after, src) -> str:
    """把决策门源节点输出压缩成纯文本摘要（Lead 决策只读文本，几百 token）。"""
    if not after:
        return "（无源节点）"
    if not isinstance(src, dict):
        return f"{after}：{str(src)[:200]}"
    parts = [f"节点「{after}」"]
    for k, v in src.items():
        if k in ("orig_render", "refined_render", "refined_polygons", "actions",
                 "vars", "original_render"):
            continue
        if k == "review_data" and isinstance(v, dict):
            # 审核节点：透出决策必需要素（verdict/建议/已自动重跑/转人工），
            # 否则 Lead 只看到「不达标」却不知怎么改、也不知审核已自动重跑或转人工，
            # 只能盲目回退 execute 原样重跑（gate_review 死循环根因）。
            rd = v
            sub = [f"review.verdict={rd.get('verdict') or '未知'}"]
            if rd.get("review_status"):
                sub.append(f"review.review_status={rd.get('review_status')}")
            if rd.get("rerun_same_task"):
                sub.append(
                    "review.rerun_same_task=1（审核/人工已发起同任务重新入队重跑，"
                    "任务 id 不变，后续闭环由重跑终态信号链负责）"
                )
            if rd.get("pending_review_reason"):
                sub.append(f"review.pending_review_reason={rd.get('pending_review_reason')}")
            suggs = [
                s for s in (rd.get("suggestions") or [])
                if isinstance(s, dict) and s.get("action")
            ]
            if suggs:
                s_lines = []
                for s in suggs[:3]:
                    if s.get("value") is not None:
                        s_lines.append(f"{s.get('target')}={s.get('value')}({s.get('action')})")
                    else:
                        s_lines.append(f"{s.get('target')}({s.get('action')})")
                sub.append("review.suggestions=" + "; ".join(s_lines))
            parts.append("；".join(sub))
            continue
        if k == "params" and isinstance(v, dict):
            v = _params_summary(v) or "{}"
        if k == "plan_params" and isinstance(v, dict):
            v = ", ".join(str(a) for a in v)[:120]
        if isinstance(v, (dict, list)):
            try:
                v = json.dumps(v, ensure_ascii=False)[:200]
            except Exception:  # noqa: BLE001
                continue
        if v in (None, "", [], {}):
            continue
        parts.append(f"{k}={v}")
    return "；".join(parts)[:1200]


def _lead_gate_decision(label, summary_text, targets, budget, cancel_check):
    """调 Lead 编排模型做节点决策（失败 → 缺省 continue，由 run_lead_gate 兜底）。"""
    from ..agents.lead.orchestrate import run_lead_gate

    return run_lead_gate(
        label, summary_text, targets=targets,
        retry_budget_left=budget, cancel_check=cancel_check,
    )


def _gate_user_resolve(decision, node_id, after, confirm_factory):
    """decision 节点 action=user → 复用 confirm 通道转用户确认。"""
    question = str(decision.get("question") or "Lead 决策门需要你确认")
    options = list(decision.get("options") or ["确认继续", "让我修正重来"])
    if confirm_factory is None:
        return {"action": "continue", "reason": "无用户确认通道，决策门默认继续"}
    try:
        handler = confirm_factory("decision_user", node_id)
        content = {
            "kind": "lead_gate",
            "question": question,
            "options": options,
            "decision": {k: v for k, v in decision.items() if k != "options"},
        }
        answer = handler(question, options, content=content)
    except LlmCancelled:
        raise
    except Exception as exc:  # noqa: BLE001 —— 确认通道异常，决策门中止，不阻断异常上抛
        logger.warning("决策门 user 确认通道异常: %s", exc)
        return {"action": "abort", "reason": f"用户确认通道异常：{exc}"}
    if bool(answer.get("ok")):
        return {"action": "continue", "reason": "用户确认继续"}
    feedback = str(answer.get("feedback") or "").strip()
    if feedback:
        return {"action": "retry", "target": after, "feedback": feedback,
                "reason": "用户补充修正，回退重跑"}
    return {"action": "abort", "reason": "用户未确认，决策门终止"}


def _budget_exhaust_user_resolve(node_id, question, options, decision, confirm_factory):
    """预算耗尽后的用户定夺（不复用通用 confirm 的 abort 语义，绝不卡停）：

    - 用户确认（approved=True）→ 接受当前结果（action=continue，任务置 REVIEWED，
      报告节点继续生成，报告跟随最终被接受的任务）；
    - 用户否定/超时（approved=False）→ 按 Lead 建议授权最后一次重跑
      （action=retry，不消耗自动预算；重跑后无论结果如何均被接受，
      绝不无限弹窗/无限重跑）；
    - 无确认通道 / 通道异常 → 默认接受（继续，绝不静默中止卡停）。
    """
    if confirm_factory is None:
        return {"action": "continue", "reason": "无用户确认通道，默认接受当前结果"}
    try:
        handler = confirm_factory("decision_user", node_id)
        content = {
            "kind": "lead_gate_budget_exhausted",
            "question": question,
            "options": options,
            "decision": decision,
        }
        answer = handler(question, options, content=content)
    except LlmCancelled:
        raise
    except Exception as exc:  # noqa: BLE001 —— 通道异常不阻断：默认接受继续
        logger.warning("决策门预算耗尽用户定夺通道异常（默认接受）: %s", exc)
        return {"action": "continue", "reason": f"用户确认通道异常，默认接受：{exc}"}
    if bool(answer.get("ok")):
        return {"action": "continue", "reason": "用户接受当前审核结果"}
    return {"action": "retry", "reason": "用户授权按 Lead 建议重跑一次（最后机会）"}


def _gate_action_summary(decision) -> str:
    action = decision.get("action", "continue")
    reason = decision.get("reason") or ""
    if action == "retry":
        return f"Lead 决策：回退到 {decision.get('target')} 重跑（{reason}）"
    if action == "user":
        return f"Lead 决策：转用户确认（{reason}）"
    if action == "abort":
        return f"Lead 决策：终止整体（{reason}）"
    return f"Lead 决策：继续（{reason}）"


def _handle_decision_gate(node, vars, index, label, *, run_id, ctx, trace, event_sink,
                          cancel_check, confirm_factory, gate_enabled,
                          retry_budget, gate_used):
    """执行一个 decision 节点：读源节点结果 → Lead 决策 → 记录 gate 步骤，返回决策 dict。

    返回 {"action": "continue"|"retry"|"abort", "target"?, "feedback"?, "reason"?}。
    - user 动作在函数内经 confirm 通道消解为 continue/retry/abort；
    - 降级默认 continue（Lead 决策不可用不阻断流水线）；LlmCancelled 上抛。
    """
    node_id = _node_attr(node, "id")
    after = _node_attr(node, "after")
    src = _lookup(vars, after) if after else None
    summary_text = _decision_source_summary(after, src)
    targets = list(_node_attr(node, "targets") or [])
    used = gate_used.get(node_id, 0)
    budget = max(0, retry_budget - used)

    if not gate_enabled:
        decision = {"action": "continue", "reason": "决策门未启用"}
    else:
        decision = _lead_gate_decision(label, summary_text, targets, budget, cancel_check)

    action = decision.get("action")
    if action == "user":
        decision = _gate_user_resolve(decision, node_id, after, confirm_factory)
        action = decision.get("action", "continue")
    if action not in ("continue", "retry", "abort"):
        logger.warning("决策门动作非法 %r，按 continue 处理", action)
        decision = {"action": "continue", "reason": "决策门动作非法，默认继续"}
    if action == "retry":
        if not decision.get("target"):
            decision["target"] = after or ""
        decision.setdefault("feedback", "")

    status = "degraded" if action == "abort" else "ok"
    summary = _gate_action_summary(decision)
    entry = {"index": index, "node": node_id, "agent": label,
             "status": status, "summary": summary, "cache_hit": False,
             "gate_action": action}
    trace.append(entry)
    try:
        journal.save_result(run_id, node_id, {
            "gate_action": action, "target": decision.get("target"),
            "reason": decision.get("reason"), "summary": summary,
        })
        journal.update_step(run_id, node_id, status="done", hash=None, cache_hit=False)
    except Exception:  # noqa: BLE001 —— 决策门 journal 落盘失败不阻断
        pass
    if event_sink:
        event_sink("agent_finished", {
            "agent": label, "task": node_id, "ok": action != "abort",
            "summary": summary, "index": index, "cache_hit": False,
        })
        event_sink("agent_trace", dict(entry))
    return decision


def _run_agent_node(node, resolved, ctx, conversation_id, *, cancel_check, confirm_factory,
                    event_sink=None, index=None):
    """agent 节点：委派子智能体（llm_param 单轮提取 / 其余走 delegate executor）。

    event_sink/index：SSE 实时事件透传（与 `_run_parallel_delegation` 同语义）——
    vlm_vector 逐帧勾画快照经 delegate_to_agent_executor 的 progress_callback 发
    `vector_progress` 事件；缺失则工作流模式下 LIVE 动态勾画永远没有数据源。
    """
    agent_name = _node_attr(node, "agent", "")
    # vlm_vector 守卫（workflow 内）：「仅无 TIF 或模块不可勾画」才跳过。
    # 有意去掉「无参照模型即 skipped」——无参照矢量时改由 Lead 注入 outline 引导 vlm
    # 从零勾画（outlinable=False 的模块如大气/pH 维持跳过，防空耗 VLM）。
    if agent_name == "vlm_vector":
        module = (resolved or {}).get("module") or (ctx or {}).get("module")
        if not module:
            return {"skipped": True, "reason": "缺少模块，跳过精修", "module": module}
        if not (ctx or {}).get("tif_path"):
            return {"skipped": True, "reason": "无输入影像（TIF），跳过精修", "module": module}
        if not _module_outlinable(module):
            return {"skipped": True, "reason": f"模块「{module}」标记为不可目视勾画，跳过精修",
                    "module": module}
    step_ctx = {
        "conversation_id": conversation_id,
        "tif_path": (ctx or {}).get("tif_path"),
        "module": (resolved or {}).get("module") or (ctx or {}).get("module"),
        "params": (resolved or {}).get("params") or (ctx or {}).get("params"),
        "agent_trace": [],
    }
    # SSE 实时事件透传（LIVE 数据源）：工作流模式下若不注入 event_sink/_step_index，
    # delegate_to_agent_executor 的 vector_progress 分支不会接通 → vlm_vector 逐帧勾画
    # 快照全部到不了前端（前端 LIVE 恒「等待勾画事件」）。与 _run_parallel_delegation
    # 的 step_ctx 装配保持一致（index 用当前节点序号，前端按该 index 定位执行步骤）。
    if event_sink is not None:
        step_ctx["event_sink"] = event_sink
        step_ctx["_step_index"] = index
    if agent_name == "vlm_vector":
        # workflow 内精修确认收敛到 confirm_refine 预览弹窗（防双弹窗）；
        # 不注入 confirm_handler，vlm_vector 内部收敛判据交给 VLM 自检 + 外部用户确认。
        handler = None
    else:
        handler = confirm_factory(agent_name, _node_attr(node, "id")) if confirm_factory else None
    if handler is not None:
        step_ctx["confirm_handler"] = handler
    step_ctx["cancel_check"] = cancel_check

    if agent_name == "llm_param":
        # §12.2 单轮提取器：不进 Conversation、无意图分发/计划，只做模块+参数提取
        from ..agents.llm_param.agent import extract_single_shot

        return extract_single_shot(
            str((resolved or {}).get("message") or ""),
            module=step_ctx.get("module"),
            tif_path=step_ctx.get("tif_path"),
            cancel_check=cancel_check,
        )

    from ..agents.lead.orchestrate import delegate_to_agent_executor

    task = str((resolved or {}).get("task") or f"工作流步骤 {_node_attr(node, 'id')}")
    inputs = {k: v for k, v in (resolved or {}).items() if k != "task"}
    out = delegate_to_agent_executor(
        {"agent": agent_name, "task": task, "inputs": inputs}, step_ctx,
    )
    if isinstance(out, dict) and out.get("ok"):
        return out.get("result")
    return {
        "degraded": True,
        "error": str((out or {}).get("error") if isinstance(out, dict) else out) or "委派失败",
        "reason": "子智能体委派失败（熔断降级）",
    }


def _run_task_node(node, resolved, ctx, conversation_id, *, run_id):
    """task 节点：LLM 参数 + planner 规划值合并（规划优先）→ create_task_and_enqueue。

    resolved 来自 params 模板解析：{module, params, plan_params, refine_vector, ...}。
    建任务成功后打 `_workflow_run_id` 标记 → 审核/报告信号链跳过该任务
    （由本流水线的 review/report 节点同步负责，防双跑）。
    """
    from apps.foundation.tasks.task_factory import create_task_and_enqueue

    module = (resolved or {}).get("module")
    if not module:
        # parse 未产出模块 → planner 缺省选模块兜底（module_fallback）
        module = (resolved or {}).get("module_fallback") or _node_attr(node, "module")
    if not module:
        return {"skipped": True, "degraded": True, "error": "缺少模块，无法创建算法任务"}
    base = dict((resolved or {}).get("params") or {})
    plan = dict((resolved or {}).get("plan_params") or {})
    try:
        from apps.agent.agents.planner.rules import merge_plan_params

        merged, dropped = merge_plan_params(base, plan, module)
    except Exception:  # noqa: BLE001 —— 规划合并失败降级朴素合并
        logger.warning("workflow task 参数合并失败（降级朴素合并）: %s", module)
        merged, dropped = {**base, **plan}, []

    refine_vector = (resolved or {}).get("refine_vector")
    # 精修面仅在 confirm_refine 通过（approved）后注入；拒绝/降级时该路径为 None
    confirm = (resolved or {}).get("_confirm")
    if refine_vector and (confirm is None or confirm.get("approved")):
        merged["refine_vector"] = refine_vector

    tif_path = (ctx or {}).get("tif_path")
    input_files = list((resolved or {}).get("files") or [])
    if not input_files and tif_path:
        input_files = [tif_path]
    try:
        task_id = create_task_and_enqueue(module, merged, input_files=input_files)
        if run_id:
            _mark_workflow_run(task_id, run_id)
    except Exception as exc:  # noqa: BLE001 —— 建任务失败熔断该步
        logger.warning("workflow task 建任务失败: %s", exc)
        return {"skipped": True, "degraded": True, "error": f"创建算法任务失败：{exc}"}
    return {
        "task_id": task_id, "status": "pending", "module": module,
        "params": merged, "dropped_plan_params": dropped,
    }


def _run_confirm_node(node, resolved, ctx, conversation_id, *, run_id, vars, nodes, index,
                      event_sink, cancel_check, confirm_factory):
    """confirm 节点：经 Lead 弹窗向用户确认（content_source 组装 content；可带重跑）。

    - content_source 引用前置节点输出：含 orig_render/refined_render → kind=refine_confirm
      预览弹窗；否则 module+params 摘要（kind=params）；
    - 前序无结果（refine 被守卫跳过/降级）→ 直接「已跳过」放行（不阻塞）；
    - 用户拒绝：带 feedback 且可重跑（retry_agent + retry_max 内）→ 重跑 agent 再确认；
      否则按 on_reject（degrade|skip|fail）处理；
    - 重跑轮次存 journal state（retry_count，断连恢复续算）；resume 时已答结果由
      run_workflow 缓存复用（本节点仅处理需重跑/拒绝路径）。
    """
    node_id = _node_attr(node, "id")
    question = str(_node_attr(node, "question_template") or "请确认以下内容")
    choices = list(_node_attr(node, "choices") or ["确认继续", "取消"])
    on_reject = str(_node_attr(node, "on_reject") or "degrade").lower()
    content_source = _node_attr(node, "content_source")
    retry_agent = _node_attr(node, "retry_agent")
    retry_max = max(0, int(_node_attr(node, "retry_max") or 2))

    # 前序无结果（如 refine 被守卫跳过）→ 放行（approved），不弹窗、不创建确认点
    src = _lookup(vars, content_source) if content_source else None
    if content_source and not _has_preview_content(src):
        return {"approved": True, "skipped": True,
                "reason": "前序精修无结果（跳过），不进入确认", "module": (resolved or {}).get("module")}

    handler = confirm_factory("confirm", node_id) if confirm_factory else None
    retry_count = _retry_count(run_id, node_id)
    while True:
        content = _confirm_content(node, resolved, content_source, vars, ctx=ctx)
        if handler is None:
            # 同步/无确认通道（测试）：视为批准
            return {**_confirm_passthrough(content_source, vars),
                    "approved": True, "question": question}
        answer = handler(question, choices, content=content)
        if bool(answer.get("ok")):
            return {**_confirm_passthrough(content_source, vars),
                    "approved": True, "question": question}
        # 拒绝
        feedback = str(answer.get("feedback") or "").strip()
        if retry_agent and retry_max > 0 and retry_count < retry_max and feedback:
            retry_count += 1
            _persist_retry_count(run_id, node_id, retry_count)
            _rerun_agent_node(
                retry_agent, ctx, conversation_id, feedback,
                run_id=run_id, vars=vars, nodes=nodes, index=index,
                event_sink=event_sink, cancel_check=cancel_check,
                confirm_factory=confirm_factory,
            )
            continue
        reason = f"用户未确认（{feedback}）" if feedback else "用户未确认"
        if on_reject == "skip":
            return {"approved": False, "skipped": True, "degraded": True, "reason": reason}
        if on_reject == "fail":
            raise RuntimeError(reason)
        return {"approved": False, "degraded": True, "reason": reason,
                "module": (resolved or {}).get("module")}


def _confirm_content(node, resolved, content_source, vars, ctx=None):
    """组装弹窗 content：content_source 含面集 → refine_confirm（预览图 + 面数/置信度）；
    否则 module+params 摘要（kind=params）。预览图取节点输出已带渲染，resume 从 journal
    加载被剥离时按需重渲染（_render_geojson_preview）。
    """
    src = _lookup(vars, content_source) if content_source else None
    if isinstance(src, dict):
        preview = _preview_pair(src, ctx)
        if preview is not None:
            try:
                n_orig = _count_geojson_features(src.get("orig_polygons"))
            except Exception:  # noqa: BLE001
                n_orig = None
            try:
                n_ref = _count_geojson_features(src.get("refined_polygons"))
            except Exception:  # noqa: BLE001
                n_ref = None
            return {
                "kind": "refine_confirm",
                **preview,
                "orig_count": n_orig,
                "refined_count": n_ref,
                "confidence": src.get("confidence"),
                "steps": src.get("steps"),
                "actions": src.get("actions"),
                "degraded": bool(src.get("degraded") or src.get("skipped")),
                "reason": src.get("reason"),
            }
    module = (resolved or {}).get("module")
    params = (resolved or {}).get("params")
    if module is None and isinstance(src, dict):
        module = src.get("module")
    if params is None and isinstance(src, dict):
        params = src.get("params")
    return {
        "kind": "params",
        "module": module,
        "params": _params_summary(params),
        "question": _node_attr(node, "question_template"),
    }


def _preview_pair(src, ctx):
    """原面/精修面预览对：优先节点输出已带渲染图；resume 无渲染 → 按需重渲染。"""
    if not isinstance(src, dict):
        return None
    if not (src.get("refined_polygons") or src.get("orig_polygons")):
        return None
    orig_render = src.get("orig_render")
    refined_render = src.get("refined_render")
    tif = (ctx or {}).get("tif_path")
    if (orig_render is None or refined_render is None) and tif:
        if orig_render is None:
            orig_render = _render_geojson_preview(tif, src.get("orig_polygons"))
        if refined_render is None:
            refined_render = _render_geojson_preview(tif, src.get("refined_polygons"))
    return {"orig_render": orig_render, "refined_render": refined_render}


def _render_geojson_preview(tif_path, geojson):
    """GeoJSON 面集 → 影像+红面叠加 base64（复用 vlm_vector 渲染器；失败回退无预览）。"""
    try:
        from apps.agent.agents.vlm_vector.agent import _render_preview_dataurl

        return _render_preview_dataurl(tif_path, _geojson_polygons(geojson))
    except Exception:  # noqa: BLE001 —— 渲染失败回退文本（不阻断确认）
        return None


def _geojson_polygons(geojson) -> list:
    """GeoJSON FeatureCollection（str 或 dict）→ shapely 面列表；失败返回空列表。"""
    if not geojson:
        return []
    if isinstance(geojson, str):
        try:
            geojson = json.loads(geojson)
        except (json.JSONDecodeError, TypeError):
            return []
    try:
        from shapely.geometry import shape
    except Exception:  # noqa: BLE001
        return []
    out = []
    for f in (geojson or {}).get("features") or []:
        feats = f if isinstance(f, dict) else {}
        g = feats.get("geometry")
        if not g:
            continue
        try:
            out.append(shape(g))
        except Exception:  # noqa: BLE001 —— 单个面解析失败跳过
            continue
    return out


def _has_preview_content(src) -> bool:
    return bool(
        isinstance(src, dict)
        and (src.get("refined_polygons") or src.get("orig_render") or src.get("refined_render"))
    )


def _confirm_passthrough(content_source, vars):
    """透传 content_source 节点输出（去预览大对象）供下游消费（如 refined_polygons）。"""
    src = _lookup(vars, content_source) if content_source else None
    out = dict(src) if isinstance(src, dict) else {}
    out.pop("orig_render", None)
    out.pop("refined_render", None)
    return out


def _rerun_agent_node(retry_agent, ctx, conversation_id, feedback, *, run_id, vars, nodes, index,
                      event_sink, cancel_check, confirm_factory):
    """confirm 拒绝带补充指令 → 有界重跑 retry_agent 节点（如 vlm_vector 精修）。

    - feedback 追加到节点 intent（intent_text/message），输出覆盖 vars[retry_agent]；
    - 重跑强制 cache_miss（update_step hash=None，防 resume 误复用旧结果）；
    - 事件沿用 agent_started/agent_finished/agent_trace（retry=True 标注），
      index 复用循环当前确认点位置（execstate 游标对位）。
    """
    agent_node = nodes.get(retry_agent) if isinstance(nodes, dict) else None
    if agent_node is None:
        logger.warning("confirm 重跑节点 %s 不存在（忽略）", retry_agent)
        return
    tpl = _node_template(agent_node)
    resolved_agent = resolve_refs(tpl, vars) or {}
    intent_key = (
        "intent_text" if "intent_text" in resolved_agent
        else ("message" if "message" in resolved_agent else None)
    )
    if intent_key:
        existing = str(resolved_agent.get(intent_key) or "").strip()
        resolved_agent[intent_key] = (
            f"{existing} 补充指令：{feedback}".strip() if existing else f"补充指令：{feedback}"
        )
    label = _node_label(agent_node)
    if event_sink:
        event_sink("agent_started", {"agent": label, "task": retry_agent,
                                     "index": index, "retry": True})
    new_result = _run_agent_node(
        agent_node, resolved_agent, ctx, conversation_id,
        cancel_check=cancel_check, confirm_factory=confirm_factory,
    )
    try:
        journal.save_result(run_id, retry_agent, _journal_clean(new_result))
        journal.update_step(run_id, retry_agent, status="done", hash=None, cache_hit=False)
    except Exception:  # noqa: BLE001 —— journal 异常不阻断重跑
        pass
    vars[retry_agent] = new_result
    degraded = bool(isinstance(new_result, dict)
                    and (new_result.get("degraded") or new_result.get("skipped")))
    summary = _node_summary(agent_node, new_result)
    entry = {"index": index, "node": retry_agent, "agent": label,
             "status": "degraded" if degraded else "ok",
             "summary": summary, "cache_hit": False, "retry": True}
    if event_sink:
        event_sink("agent_finished", {
            "agent": label, "task": retry_agent, "ok": not degraded,
            "summary": summary, "index": index, "cache_hit": False, "retry": True,
        })
        event_sink("agent_trace", dict(entry))


def _run_review_node(node, resolved, ctx, conversation_id, *, run_id, vars, cancel_check):
    """review 节点：轮询任务终态 → 幂等同步复跑审核（复用信号链 run_task_review_impl）。

    标记任务（_workflow_run_id 由 execute 节点写入）信号链会跳过，故此处同步复跑。
    异常兜底：清标记 → dispatch_review 转信号链，任务不被困死。
    """
    from apps.agent.tasks.review import dispatch_review, run_task_review_impl
    from apps.foundation.models import TaskResult

    task_id = (resolved or {}).get("task_id") or _lookup(
        vars, _node_attr(node, "task_id_ref", "execute.task_id"))
    if not _valid_task_id(task_id):
        return {"skipped": True, "degraded": True, "reason": "无算法任务，跳过审核"}
    terminal = taskwait.poll_task_until_terminal(
        task_id,
        cancel_check=cancel_check,
        timeout=getattr(settings, "WORKFLOW_TASK_WAIT_TIMEOUT", 600),
        interval_min=getattr(settings, "WORKFLOW_TASK_POLL_INTERVAL_MIN", 2),
        interval_max=getattr(settings, "WORKFLOW_TASK_POLL_INTERVAL_MAX", 10),
    )
    if terminal is None:
        return {"skipped": True, "degraded": True,
                "reason": "等待任务终态超时/任务不存在", "task_id": task_id}
    task = terminal
    if task.review_data or task.status in TaskResult.REVIEW_TERMINAL_STATUSES:
        # 已审（幂等/重跑子任务链已审）：直接读结论
        return {
            "skipped": True, "skipped_redundant": True,
            "review_status": task.status, "task_id": task_id,
            "verdict": (task.review_data or {}).get("verdict"),
            "conclusion": (task.result_data or {}).get("conclusion"),
            "review_data": task.review_data,
        }
    auto_rerun = bool(_node_attr(node, "auto_rerun", True))
    try:
        reviewed, review = run_task_review_impl(task_id, auto_rerun=auto_rerun)
    except Exception as exc:  # noqa: BLE001 —— 熔断兜底转信号链
        logger.warning("review 节点同步审核异常（转信号链兜底）: %s", exc)
        _release_workflow_marker(task_id)
        try:
            dispatch_review(task_id)
        except Exception:  # noqa: BLE001
            pass
        return {"degraded": True, "reason": f"审核节点异常：{exc}，已转信号链兜底",
                "task_id": task_id}
    reviewed = reviewed or _get_task(task_id)
    review = review or (reviewed.review_data if reviewed else None)
    return {
        "review_status": reviewed.status if reviewed else None,
        "verdict": (review or {}).get("verdict"),
        "conclusion": ((reviewed.result_data or {}).get("conclusion") if reviewed else None),
        "review_data": (reviewed.review_data if reviewed and reviewed.review_data else (review or {})),
        "task_id": task_id,
    }


def _run_report_node(node, resolved, ctx, conversation_id, *, run_id, vars):
    """report 节点：审核终态门控 → 同步幂等生成报告（复用 run_task_report_impl）。

    门控：仅 REVIEWED 或无 review_data 的 SUCCESS（review 不活跃）生成；
    FAILED/REJECTED → 门控跳过（真实失败）；同任务重新入队（rerun_same_task）/
    PENDING_REVIEW（待用户/Lead 定夺）→ 良性交接跳过，报告由最终接受的终态
    （REVIEWED）信号链继续闭环。
    """
    from apps.agent.tasks.report import run_task_report_impl
    from apps.foundation.models import TaskResult

    task_id = (resolved or {}).get("task_id") or _lookup(
        vars, _node_attr(node, "task_id_ref", "execute.task_id"))
    if not _valid_task_id(task_id):
        return {"skipped": True, "degraded": True, "reason": "无算法任务，跳过报告"}
    task = _get_task(task_id)
    if task is None:
        return {"skipped": True, "degraded": True, "reason": f"任务不存在：{task_id}"}
    status = task.status
    reportable = status == TaskResult.Status.REVIEWED or (
        status == TaskResult.Status.SUCCESS
        and not _post_review_active()
        and not task.review_data
    )
    if not reportable:
        # 区分「重跑/定夺交接」与「真实失败」：新语义下审核不达标不自动建子任务，
        # 由 Lead/用户定夺——同任务重新入队（review_data.rerun_same_task，任务 id 不变）
        # 或置 PENDING_REVIEW（等待用户/Lead 定夺）都是正常过渡，报告由最终被接受的
        # 终态（REVIEWED）信号链闭环，按良性 skipped 处理（不标红、不进 degradations）；
        # FAILED/REJECTED 等真实未通过才 degraded。
        handoff = isinstance(task.review_data, dict) and (
            bool(task.review_data.get("rerun_same_task"))
            or status == TaskResult.Status.PENDING_REVIEW
        )
        return {"skipped": True, "degraded": not handoff,
                "reason": ("审核已发起同任务重新入队/待定夺，报告由最终接受的终态信号链继续闭环"
                           if handoff else "审核未终态/失败，报告由后续闭环"),
                "task_id": task_id, "task_status": status}
    task_brief = None
    brief_ref = _node_attr(node, "task_brief_ref")
    if brief_ref and isinstance(vars, dict):
        task_brief = _lookup(vars, brief_ref)
    try:
        _reported, report = run_task_report_impl(task_id, task_brief=task_brief)
    except Exception as exc:  # noqa: BLE001 —— 保留已有 report 降级
        logger.warning("report 节点生成异常（保留已有报告降级）: %s", exc)
        return {"degraded": True, "reason": f"报告生成失败：{exc}",
                "existing_report": (task.result_data or {}).get("report"),
                "task_id": task_id}
    # report agent 熔断降级时返回 {"degraded": True, "existing_report":...} dict
    # （非成功报告），必须识别之，避免把降级结果误判为「报告已生成」（伪成功，
    # 类比 vlm refine 未显式 finalize 的伪故障）。只有非降级的报告 dict 才算成功。
    report_degraded = isinstance(report, dict) and bool(report.get("degraded"))
    if report_degraded:
        return {"degraded": True,
                "reason": (report.get("reason") or "report agent 报告生成降级")[:300],
                "existing_report": report.get("existing_report"),
                "task_id": task_id}
    return {
        "report_status": "ok" if report else "degraded",
        "report_available": bool(report),
        "summary": _report_summary(report),
        "task_id": task_id,
    }


# ---------------- 审核/报告辅助 ----------------
def _post_review_active():
    """review 信号链是否活跃（与 report.py 语义一致）。"""
    if not getattr(settings, "REVIEW_ENABLED", True):
        return False
    return getattr(settings, "REVIEW_TASK_HOOK", True)


def _get_task(task_id):
    try:
        from apps.foundation.models import TaskResult

        return TaskResult.objects.filter(id=task_id).first()
    except Exception:  # noqa: BLE001 —— 查询失败按任务缺失处理
        return None


def _valid_task_id(task_id) -> bool:
    """task_id 合法性：非空字符串或正整数（create_task_and_enqueue 返回 int id）。"""
    if isinstance(task_id, str):
        return bool(task_id.strip())
    return isinstance(task_id, int) and task_id > 0


def _accept_task_reviewed(task_id):
    """用户/流程接受当前审核结果：任务置 REVIEWED（报告节点门控放行）。

    语义（§10.9 新：「报告跟随最终被接受的任务」）：审核未达标、Lead 决策门
    预算耗尽转用户定夺时，用户选「接受当前结果」→ 把 execute 任务置 REVIEWED
    并保留审核证据（review_data 追加 human_accepted=True），report 节点据此
    生成报告。幂等：已是 REVIEWED / 任务不存在 / 无审核记录时防御跳过。
    """
    from apps.foundation.models import TaskResult

    if not _valid_task_id(task_id):
        return None
    task = _get_task(task_id)
    if task is None or task.status == TaskResult.Status.REVIEWED:
        return task
    task.status = TaskResult.Status.REVIEWED
    rd = dict(task.result_data or {})
    if not rd.get("conclusion"):
        rr = task.review_data or {}
        if rr.get("conclusion"):
            rd["conclusion"] = rr["conclusion"]
    task.result_data = rd
    rv = dict(task.review_data or {})
    rv["human_accepted"] = True
    task.review_data = rv
    task.save(update_fields=["status", "result_data", "review_data"])
    task.add_stage_event("review", "用户接受当前审核结果（置 REVIEWED）",
                         agent="review", extra={"human_accepted": True})
    return task


def _mark_workflow_run(task_id, run_id) -> None:
    """建任务后写 result_data["_workflow_run_id"]=run_id（信号链双跑守卫）。

    标记只写 execute 节点直建的任务；review 生成的重跑子任务不继承标记
    （子任务仍由信号链继续审核/报告）。
    """
    from apps.foundation.models import TaskResult

    try:
        task = TaskResult.objects.filter(id=task_id).first()
        if task is None:
            return
        rd = dict(task.result_data or {})
        if rd.get("_workflow_run_id") != run_id:
            rd["_workflow_run_id"] = run_id
            task.result_data = rd
            task.save(update_fields=["result_data"])
    except Exception:  # noqa: BLE001 —— 标记失败不阻断主链路
        logger.warning("workflow 标记任务 %s 失败（run=%s）", task_id, run_id)


def _release_workflow_marker(task_id):
    """清 result_data["_workflow_run_id"]（review 节点兜底转信号链前使用）。"""
    task = _get_task(task_id)
    if task is None:
        return
    try:
        rd = dict(task.result_data or {})
        if rd.pop("_workflow_run_id", None) is not None:
            task.result_data = rd
            task.save(update_fields=["result_data"])
    except Exception:  # noqa: BLE001 —— 清标记失败不阻断兜底
        pass


def _report_summary(report) -> str:
    """报告一句话摘要（SSE agent_finished / trace 用）。"""
    if not isinstance(report, dict):
        return "报告已生成"
    if report.get("summary"):
        return str(report["summary"])[:200]
    for key in ("report", "sections"):
        val = report.get(key)
        if isinstance(val, list) and val and isinstance(val[0], dict) and val[0].get("title"):
            return f"报告已生成（{len(val)} 节）"
    if report.get("degraded"):
        return "报告生成降级（保留已有）"
    return "报告已生成"


# ---------------- 节点辅助 ----------------
def _node_attr(node, key, default=None):
    return getattr(node, key, None) if not isinstance(node, dict) else node.get(key, default)


def _node_type(node) -> str:
    return (getattr(node, "type", None) if not isinstance(node, dict)
            else node.get("type", NODE_TYPE_AGENT)) or NODE_TYPE_AGENT


def _node_condition(node):
    return getattr(node, "if_", None) if not isinstance(node, dict) else node.get("if")


def _node_spec(node) -> dict:
    """节点 → 可哈希序列化 dict（步骤哈希用；dataclass 转 asdict）。"""
    if isinstance(node, dict):
        return dict(node)
    try:
        from dataclasses import asdict

        return asdict(node)
    except Exception:  # noqa: BLE001
        return {"id": _node_attr(node, "id")}


def _node_template(node) -> dict:
    """节点模板：agent/confirm/review/report 用 inputs、task 用 params。"""
    if isinstance(node, dict):
        return dict(node.get("inputs") or node.get("params") or {})
    return dict(getattr(node, "inputs", None) or getattr(node, "params", None) or {})


def _node_label(node) -> str:
    """事件/进度条展示标签：label 优先，缺省回退 agent 名/模块名/类型中文名。"""
    label = _node_attr(node, "label") or ""
    if label:
        return str(label)
    ntype = _node_type(node)
    if ntype == NODE_TYPE_CONFIRM:
        return "确认"
    if ntype == NODE_TYPE_REVIEW:
        return "审核"
    if ntype == NODE_TYPE_REPORT:
        return "报告"
    return _node_attr(node, "agent", "") or _node_attr(node, "module", "") or "workflow"


def _node_summary(node, result) -> str:
    """一句话步骤摘要（供 SSE agent_finished 与统一汇报）。"""
    if not isinstance(result, dict):
        return str(result)[:200]
    if result.get("approved") and not (result.get("degraded") or result.get("skipped")):
        return "已确认"
    if result.get("review_status"):
        verdict = str(result.get("verdict") or "")
        suffix = f"，{verdict}" if verdict else ""
        shutdown = "，已审过（复用）" if result.get("skipped_redundant") else ""
        return f"审核完成（{result['review_status']}{suffix}{shutdown}）"
    if result.get("report_status"):
        if result.get("report_available"):
            return "报告已生成"
        return str(result.get("reason") or "报告降级（保留已有）")[:200]
    if result.get("task_id"):
        return f"已创建任务 #{result['task_id']}"
    if result.get("degraded") or result.get("skipped"):
        return str(result.get("reason") or result.get("error") or "降级/跳过")[:200]
    if result.get("refined_polygons") is not None:
        try:
            fc = (json.loads(result["refined_polygons"]) if isinstance(result["refined_polygons"], str)
                  else result["refined_polygons"])
            return f"精修完成（{len(fc.get('features', [])) if isinstance(fc, dict) else '?'} 面）"
        except (json.JSONDecodeError, TypeError):
            return "精修完成"
    if result.get("plan_params"):
        keys = ", ".join(str(k) for k in result["plan_params"])[:120]
        return f"规划完成（{keys}）"
    if result.get("params") is not None:
        return "参数提取完成"
    return result.get("summary", "完成")


# ---------------- journal 落盘瘦身（渲染图大对象不落盘，现渲染）----------------
_RENDER_KEYS = frozenset({"orig_render", "refined_render"})


def _journal_clean(result):
    """落盘前剥离渲染图 base64 大对象（journal 瘦身；确认弹窗按需重渲染）。"""
    if not isinstance(result, dict):
        return result
    return {k: v for k, v in result.items() if k not in _RENDER_KEYS}


# trace 载荷排除键：不把精修面 GeoJSON/渲染图/文件列表塞进 agent_trace（前端另取任务号/渲染）
_TRACE_SKIP_KEYS = frozenset({"refine_vector", "orig_render", "refined_render", "files"})


def _trace_result_payload(result):
    """trace/SSE 追加展示载荷：llm_param 的 module/params、planner 的 plan_params、
    execute/review/report 节点的 task_id。

    使前端执行卡概览与 llm_param 步骤详情能显示具体参数（此前 trace 只有摘要，
    参数提取结果的 module/params 不随 agent_trace 下发 → 前端一直拿不到参数）。
    **task_id 必随 trace 下发**：工作流模式无 lead_exec 事件，前端只能从 agent_trace
    捞任务号落 store.task——缺此键 done 后不启动轮询，审核/报告全在后台静默完成，
    前端报告/下载入口恒空（519 反馈根因）。
    """
    if not isinstance(result, dict):
        return {}
    out = {}
    if result.get("task_id"):
        out["task_id"] = result["task_id"]
    if result.get("module"):
        out["module"] = result["module"]
    if isinstance(result.get("params"), dict):
        out["params"] = {
            k: v for k, v in result["params"].items()
            if k not in _TRACE_SKIP_KEYS and v not in (None, "")
        }
    if isinstance(result.get("plan_params"), dict):
        out["plan_params"] = result["plan_params"]
    # vlm_vector 精修/从零勾画的最终面集：随 trace 下发 → 前端 done 后回填
    # LIVE 勾画视图（与 plan 模式 delegate 侧 trace_entry["refined_polygons"]
    # 语义对齐；缺此键工作流模式前端「最终勾画面」恒空）。
    if result.get("refined_polygons"):
        out["refined_polygons"] = result["refined_polygons"]
    return out


# ---------------- confirm 重跑轮次持久化 ----------------
def _retry_count(run_id, node_id) -> int:
    try:
        if not run_id:
            return 0
        state = journal.read_state(run_id)
        for st in (state or {}).get("steps") or []:
            if st.get("id") == node_id:
                return int(st.get("retry_count") or 0)
    except Exception:  # noqa: BLE001 —— 读取失败按 0 计
        pass
    return 0


def _persist_retry_count(run_id, node_id, count) -> None:
    try:
        journal.update_step(run_id, node_id, retry_count=count)
    except Exception:  # noqa: BLE001 —— 持久化失败仅影响恢复续算，不阻断
        pass


def _count_geojson_features(geojson) -> int:
    if not geojson:
        return 0
    if isinstance(geojson, str):
        geojson = json.loads(geojson)
    if isinstance(geojson, dict):
        return len(geojson.get("features") or [])
    return 0


_SKIP_PARAM_KEYS = frozenset({"refine_vector", "orig_render", "refined_render",
                              "vector_refinement", "files"})


def _params_summary(params):
    """参数摘要短串（弹窗展示 + SSE content，防大对象/敏感路径入内容）。"""
    if not isinstance(params, dict):
        return ""
    parts = []
    for k, v in params.items():
        if k in _SKIP_PARAM_KEYS:
            continue
        if isinstance(v, (dict, list)):
            continue
        parts.append(f"{k}={v}")
    return "，".join(parts)[:300]


__all__ = [
    "resolve_refs", "eval_condition", "run_workflow",
    "_execute_node", "_run_agent_node", "_run_task_node",
    "_run_confirm_node", "_run_review_node", "_run_report_node",
]