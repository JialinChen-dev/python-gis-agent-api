"""Lead 编排引擎（plan §8.1/§8.2）：计划生成、委派执行、统一回复。

分层规则（plan §2）：本模块属于 `agents/llm_param/`（Lead 内部构件），
可调 `tools/`、`util/`、`agents/`（注册表），不经 tools/ 反向依赖。

职责：
- `generate_plan`：Lead 用 AGENT_ORCHESTRATOR_MODEL 生成委派计划
- `execute_plan`：按计划步骤顺序委派子 agent，记录 agent_trace
- `delegate_to_agent_executor`：供 DelegateToAgentTool 注入的 executor
- `generate_unified_reply`：Lead 生成自然语言统一回复，替代 build_result_text
- `build_agents_catalog`：从 AGENTS 注册表派生可委派子 agent 目录
"""
import json
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from django.conf import settings

from apps.agent.agents import get_agent
from apps.agent.util.llm_client import LlmCancelled, chat_completion

from .classify import VALID_INTENTS, _fallback_intent
from .prompts import (
    _lead_decide_system_prompt,
    _lead_decide_user_prompt,
    _lead_plan_system_prompt,
    _lead_plan_user_prompt,
    _lead_unified_reply_prompt,
)

logger = logging.getLogger(__name__)

# 子 agent 名（Lead 自身不可委派给自己；planner 为阶段五第 3 个 agent，plan §9.7）
_SUB_AGENT_NAMES = ("vlm_vector", "planner")


def build_agents_catalog():
    """从 AGENTS 注册表派生可委派子 agent 目录（排除 Lead 自身）。"""
    catalog = []
    for name in _SUB_AGENT_NAMES:
        agent = get_agent(name)
        if agent is None:
            continue
        catalog.append({
            "name": agent.name,
            "description": agent.description,
            "requires_approval": getattr(agent, "requires_approval", False),
        })
    return catalog


def _orchestrator_model():
    return getattr(settings, "AGENT_ORCHESTRATOR_MODEL", None) or getattr(settings, "LLM_MODEL", None)


def _orchestrator_chat(messages, cancel_check=None):
    """用编排模型发一条无工具 LLM 调用，返回 content 或 None。"""
    from apps.agent.util.llm_client import LlmError

    model = _orchestrator_model()
    try:
        msg = chat_completion(
            messages, model=model, tools=None, tool_choice=None,
            cancel_check=cancel_check,
        )
        if not isinstance(msg, dict):
            return None
        return (msg.get("content") or "").strip() or None
    except LlmError as exc:
        logger.warning("编排模型调用失败: %s", exc)
        return None


def generate_plan(conversation, message, context, cancel_check=None):
    """Lead 生成委派计划（plan §8.2 计划循环）。

    context: dict，含 selected_module/params/region 等上下文信息。
    返回 {"plan": str, "steps": [...], "awaiting_approval": True}；
    失败降级返回空计划（直接进入旧路径 parse）。
    """
    catalog = build_agents_catalog()
    if not catalog:
        # 无可委派子 agent，跳过计划段
        return {"plan": "无需委派子智能体，直接解析参数。", "steps": [], "awaiting_approval": False}

    system_prompt = _lead_plan_system_prompt(catalog)
    user_prompt = _lead_plan_user_prompt(message, context)

    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]

    raw = _orchestrator_chat(messages, cancel_check=cancel_check)
    plan_data = _parse_plan_response(raw)

    if plan_data is None:
        # 降级：返回空计划，走旧路径 parse
        logger.warning("Lead 计划生成失败，降级旧路径 parse")
        return {"plan": "计划生成失败，直接解析参数。", "steps": [], "awaiting_approval": False}

    requires = getattr(settings, "AGENT_PLAN_REQUIRE_APPROVAL", True)
    return {
        "plan": plan_data.get("plan", ""),
        "steps": plan_data.get("steps", []),
        "awaiting_approval": requires,
    }


def _parse_plan_response(raw):
    """从 LLM 响应中解析计划 JSON；失败返回 None。"""
    if not raw:
        return None
    # 尝试直接解析
    try:
        data = json.loads(raw)
        if isinstance(data, dict) and "steps" in data:
            return data
    except json.JSONDecodeError:
        pass
    # 尝试从文本中提取 JSON 块
    import re
    m = re.search(r'\{[^{}]*"steps"\s*:\s*\[.*?\][^{}]*\}', raw, re.DOTALL)
    if m:
        try:
            data = json.loads(m.group(0))
            if isinstance(data, dict) and "steps" in data:
                return data
        except json.JSONDecodeError:
            pass
    return None


def _first_json_object(text):
    """扫描文本中第一个平衡的顶层 JSON 对象子串（支持嵌套花括号），无则 None。

    steps 内的 inputs 含嵌套花括号，简单 `\{.*?\}` 非贪婪会提前截断，故作平衡扫描。
    """
    start = text.find("{")
    while start != -1:
        depth = 0
        in_str = False
        esc = False
        for i in range(start, len(text)):
            c = text[i]
            if esc:
                esc = False
                continue
            if c == "\\" and in_str:
                esc = True
                continue
            if c == '"':
                in_str = not in_str
                continue
            if in_str:
                continue
            if c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
                if depth == 0:
                    return text[start:i + 1]
        start = text.find("{", start + 1)
    return None


def _parse_decision_response(raw):
    """解析融合首轮决策响应；须含合法 intent（parse/kb/direct/search），否则返回 None。"""
    if not raw:
        return None
    try:
        data = json.loads(raw)
        if isinstance(data, dict) and data.get("intent") in VALID_INTENTS:
            return data
    except json.JSONDecodeError:
        pass
    obj = _first_json_object(raw) if isinstance(raw, str) else None
    if obj:
        try:
            data = json.loads(obj)
            if isinstance(data, dict) and data.get("intent") in VALID_INTENTS:
                return data
        except json.JSONDecodeError:
            pass
    return None


def lead_decide(message, module=None, context=None, tif_path=None, cancel_check=None):
    """Lead 融合首轮决策（plan §8.8：classify 并入 Lead）。

    单次 AGENT_ORCHESTRATOR_MODEL 调用，一次返回决策，吸收原 classify_intent
    （独立 64-token 调用）与 generate_plan（计划段）。返回：
      {intent, reason, notice?}
      - kb/direct/search → 仅 intent（无 plan/steps）
      - parse 且可委派 + 带 TIF → 附 plan/steps/awaiting_approval
      - 无委派步骤或未带 TIF → steps=[]、awaiting_approval=False（走旧路径 parse）
    LLM 失败 → _fallback_intent + notice（降级告知，绝不静默）。awaiting_approval
    恒取 AGENT_PLAN_REQUIRE_APPROVAL。
    """
    catalog = build_agents_catalog()
    ctx = context or {}
    system_prompt = _lead_decide_system_prompt(catalog, ctx)
    user_prompt = _lead_decide_user_prompt(message, tif_path, ctx)

    raw = _orchestrator_chat(
        [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        cancel_check=cancel_check,
    )
    decision = _parse_decision_response(raw)
    if decision is None:
        intent = _fallback_intent(message, module, ctx)
        logger.warning("Lead 首轮决策失败，走上下文感知兜底为 %s", intent)
        return {
            "intent": intent,
            "reason": "决策生成失败，降级兜底",
            "notice": f"意图识别暂不可用，本次已按「{intent}」处理",
            "awaiting_approval": False,
        }

    intent = decision.get("intent")
    result = {"intent": intent, "reason": decision.get("reason") or ""}
    if intent != "parse":
        return result

    steps = [
        s for s in (decision.get("steps") if isinstance(decision.get("steps"), list) else [])
        if isinstance(s, dict) and s.get("agent") in _SUB_AGENT_NAMES
    ]
    result["steps"] = steps
    if steps and tif_path:
        result["plan"] = decision.get("plan") or "委派子智能体执行"
        result["awaiting_approval"] = bool(
            getattr(settings, "AGENT_PLAN_REQUIRE_APPROVAL", True)
        )
    else:
        # 无可委派步骤 / 未带 TIF：不走计划段，回旧路径 parse
        result["awaiting_approval"] = False
    return result


def _resolve_agent_inputs(agent_name, inputs, ctx):
    """组装子 agent 入参：inputs + 上下文补全（tif_path/module/params/conversation_id）。

    - vlm_vector.run 需要 `ref_gdf_4326`（EPSG:4326 参照面 GDF）。Lead 的计划步骤 inputs
      通常只含 module/province/area_name，此处从 ctx（tif_path/params）查询 PostGIS 参照面
      （与 `_apply_vector_refinement` 同逻辑）；无模块/无 model_type → 传 None（vlm_vector
      内部熔断为「无参照面可精修」）。查询失败不阻断，传 None 走熔断；
    - planner.run（§9.3 双指令）需要 module/params/tif_path/conversation_id：
      从 ctx 补全（params 为 Lead 解析出的 LLM 参数，供规划合并；conversation_id 供
      plan→execute 规划状态传递），缺失字段不阻断（planner 内部降级规则现算）。
    """
    kw = dict(inputs or {})
    module = kw.get("module") or ctx.get("module")
    if "module" in ctx and not kw.get("module"):
        kw["module"] = ctx["module"]
    if "tif_path" in ctx and not kw.get("tif_path") and agent_name in ("vlm_vector", "planner"):
        kw["tif_path"] = ctx["tif_path"]
    if agent_name == "planner":
        if "conversation_id" in ctx and not kw.get("conversation_id"):
            kw["conversation_id"] = ctx["conversation_id"]
        if "params" in ctx and not kw.get("params"):
            kw["params"] = ctx["params"]
    if agent_name == "vlm_vector" and "ref_gdf_4326" not in kw:
        kw["ref_gdf_4326"] = _resolve_ref_gdf(module, kw, ctx)
    return kw


def _resolve_ref_gdf(module, kw, ctx):
    """查询 vlm_vector 的参照面 GDF；无模块/无 model_type/查询失败返回 None。"""
    if not module:
        return None
    try:
        from apps.foundation.geo.ref_vector import REF_MODEL_TYPES, query_ref_vector
    except Exception:  # noqa: BLE001
        return None
    model_type = REF_MODEL_TYPES.get(module)
    if not model_type:
        return None
    params = dict(kw.get("params") or {})
    if ctx.get("params"):
        params = {**ctx["params"], **params}
    province = str(
        kw.get("province") or params.get("province")
        or params.get("areaname") or params.get("name") or ""
    ).strip() or None
    area_name = str(
        kw.get("area_name") or kw.get("areaname") or params.get("area_name")
        or params.get("areaname") or ""
    ).strip() or None
    tif_path = kw.get("tif_path") or ctx.get("tif_path")
    try:
        return query_ref_vector(model_type, province, area_name, tif_path)
    except Exception as exc:  # noqa: BLE001 —— 查询失败不阻断委派
        logger.warning("委派 vlm_vector 参照面查询失败: %s", exc)
        return None


def delegate_to_agent_executor(args, ctx):
    """DelegateToAgentTool 的 executor（构造注入）。

    args: {"agent": str, "task": str, "inputs": dict}
    ctx: 编排上下文，含 conversation_id/tif_path/cancel_check 等。
    返回子 agent 执行结果 dict；异常记录到 agent_trace。
    """
    agent_name = args.get("agent", "")
    task = args.get("task", "")
    inputs = args.get("inputs") or {}

    agent = get_agent(agent_name)
    if agent is None:
        return {"error": f"子智能体 {agent_name} 未注册"}

    cancel_check = ctx.get("cancel_check")
    confirm_handler = ctx.get("confirm_handler")
    trace_list = ctx.setdefault("agent_trace", [])

    started = time.time()
    trace_entry = {
        "agent": agent_name,
        "task": task,
        "status": "started",
        "started_at": started,
    }
    trace_list.append(trace_entry)

    try:
        # 组装子 agent 入参（vlm_vector 需解析 ref_gdf_4326 参照面）
        kw = _resolve_agent_inputs(agent_name, inputs, ctx)

        # planner 双指令兜底（plan §9.3）：inputs 未显式带 instruction 时，
        # 按任务描述推断「执行算法任务」→ execute，其余默认 plan（LLM 可能漏生成）
        if agent_name == "planner" and not kw.get("instruction"):
            kw["instruction"] = "execute" if any(w in task for w in ("执行", "execute")) else "plan"

        if cancel_check or confirm_handler:
            result = agent.run(**kw, cancel_check=cancel_check, confirm_handler=confirm_handler)
        else:
            result = agent.run(**kw)
        elapsed = round(time.time() - started, 2)

        trace_entry.update({
            "status": "ok",
            "elapsed": elapsed,
            "summary": _extract_summary(agent_name, result),
        })
        # UX3 降级聚合：子 agent 结果带 degraded/skipped 标记 → 记入 ctx["degradations"]
        # （由 _run_parallel_delegation 汇入外层 ctx，随 parse/done 响应下发前端展示）
        if isinstance(result, dict) and (result.get("degraded") or result.get("skipped")):
            ctx.setdefault("degradations", []).append({
                "agent": agent_name,
                "task": task,
                "reason": str(
                    result.get("reason") or result.get("error") or "降级/跳过"
                )[:300],
                "impact": "该步骤结果不可作为最终依据（降级路径）",
            })
        return {"ok": True, "result": result}
    except LlmCancelled:
        trace_entry.update({"status": "cancelled", "elapsed": round(time.time() - started, 2)})
        raise
    except Exception as exc:  # noqa: BLE001 — 单步失败不中断
        elapsed = round(time.time() - started, 2)
        logger.warning("委派 %s 失败: %s", agent_name, exc)
        trace_entry.update({
            "status": "degraded",
            "elapsed": elapsed,
            "error": str(exc),
        })
        return {"ok": False, "error": str(exc)}


def _extract_summary(agent_name, result):
    """从子 agent 结果中提取一句话摘要。"""
    if not isinstance(result, dict):
        return str(result)[:200]
    if agent_name == "vlm_vector":
        if result.get("skipped"):
            return f"跳过：{result.get('reason', '')}"
        if result.get("degraded"):
            return f"降级：{result.get('reason', '')}"
        orig = result.get("orig_polygons", "")
        refined = result.get("refined_polygons", "")
        try:
            n_orig = len(json.loads(orig).get("features", [])) if isinstance(orig, str) else 0
            n_refined = len(json.loads(refined).get("features", [])) if isinstance(refined, str) else 0
        except (json.JSONDecodeError, TypeError):
            n_orig = n_refined = "?"
        return f"面数 {n_orig} → {n_refined}，置信度 {result.get('confidence', '?')}"
    return result.get("summary", "完成")


def _plan_steps_grouped(plan_steps, skip=None):
    """保序分组：同 agent 步骤合并为一组（保留原步骤 index），返回 [(agent, [index,...]), ...]。

    plan_steps: 已被 _run_parallel_delegation 截断的原始列表，以 index 引用对位；
    skip：断连恢复需跳过的索引集合（这些步骤不分组、不委派）。
    """
    skip = set(skip or ())
    group_map = {}
    for idx, step in enumerate(plan_steps or []):
        if idx in skip:
            continue
        agent = step.get("agent", "")
        if agent in _SUB_AGENT_NAMES:
            group_map.setdefault(agent, []).append(idx)
    return [(agent, idxs) for agent, idxs in group_map.items()]


def _worker_wrapper(fn):
    """线程 worker 装饰器：入口 + finally 都归还 Django DB 连接（每线程独立连接）。

    LlmCancelled 上抛（供主线程取消），异常由 fn 内部自行转为 degraded。
    """
    from django.db import close_old_connections

    close_old_connections()
    try:
        return fn()
    finally:
        close_old_connections()


def _run_parallel_delegation(steps, ctx, *, cancel_check=None, event_sink=None,
                             confirm_factory=None, skip_indices=None):
    """并行委派核心（阶段四 §8.8 通用线程池）：按 agent 分组、组间并发。

    - 同 agent 组内串行、不同 agent 并发（ThreadPoolExecutor，max_workers=min(组数, AGENT_EXEC_MAX_WORKERS)）；
    - trace 按步骤 index 升序回填进 ctx["agent_trace"]（乱序完成仍稳定）；
    - event_sink(ev, payload)：可选，每步 agent_started/agent_finished/agent_trace 事件回调（SSE 层接 outbox 并同步游标）；
    - confirm_factory(agent_name, step_index) -> handler：可选，SSE 层注入该步确认点构造器（并行时每步独立 handler）；
    - skip_indices：可选 iterable，命中索引的步骤不委派（断连恢复跳已完成进度），其旧 trace 由游标保留、由调用方合并；
    - 不可委派的 agent 步骤记录为 skipped trace；
    - 任一步 LlmCancelled → executor.shutdown(cancel_futures=True, wait=False) → 上抛（已完成 trace 保留）。

    返回 {"agent_trace": [...], "results": {agent: task}}（不包含 skip_indices 命中的步骤）。
    """
    skip = set(skip_indices or ())
    ctx = dict(ctx)
    ctx.setdefault("agent_trace", [])

    max_rounds = getattr(settings, "AGENT_DELEGATE_MAX_ROUNDS", 3)
    plan_steps = list(steps or [])[:max_rounds]

    # 不可委派步骤 → 直接记 skipped（保序，与委派结果合并）；skip 命中的步骤整体让位（断连恢复）
    skip_entries = {}
    for idx, step in enumerate(plan_steps):
        if idx in skip:
            continue
        if step.get("agent", "") not in _SUB_AGENT_NAMES:
            skip_entries[idx] = {
                "agent": step.get("agent", ""),
                "task": step.get("task", ""),
                "status": "skipped",
                "error": f"不可委派的智能体: {step.get('agent', '')}",
            }

    def flush(merged):
        """把通过 {index: entry} 对齐后的 trace 升序写入 ctx["agent_trace"]。"""
        for idx in sorted(merged):
            ctx["agent_trace"].append({**merged[idx], "index": idx})

    groups = _plan_steps_grouped(plan_steps, skip)
    if not groups:
        flush(skip_entries)
        return {"agent_trace": ctx["agent_trace"], "results": {}}

    def run_group(agent_name, indices):
        """在单个 worker 线程内串行委派一组同 agent 步骤。返回 ([(idx, entry)...], {agent: task})。"""
        local, local_results = [], {}
        for idx in indices:
            step = plan_steps[idx]
            if cancel_check is not None and cancel_check():
                raise LlmCancelled("用户已停止执行循环")
            task = step.get("task", "")
            a = step.get("agent", "")
            if event_sink:
                event_sink("agent_started", {"agent": a, "task": task, "index": idx})
            # 每步独立 ctx 副本 + 独立 confirm_handler，避免线程共享污染；
            # agent_trace 必须换新 list（dict(ctx) 浅拷贝共享原 list，worker 会直接 append 污染）
            step_ctx = dict(ctx)
            step_ctx["agent_trace"] = []
            handler = confirm_factory(a, idx) if confirm_factory else None
            if handler is not None:
                step_ctx["confirm_handler"] = handler
            step_ctx["cancel_check"] = cancel_check
            out = delegate_to_agent_executor(
                {"agent": a, "task": task, "inputs": step.get("inputs") or {}},
                step_ctx,
            )
            # UX3：每步 ctx 的降级记录并入外层 ctx（SSE/同步路径响应统一下发）
            step_degs = step_ctx.get("degradations")
            if step_degs:
                ctx.setdefault("degradations", []).extend(step_degs)
            trace = step_ctx.get("agent_trace", [])
            entry = trace[-1] if trace else {"status": "degraded", "error": "无委派 trace"}
            local.append((idx, entry))
            local_results[a] = task
            if event_sink:
                event_sink("agent_finished", {
                    "agent": a, "task": task, "ok": bool(out and out.get("ok")),
                    "summary": entry.get("summary"), "index": idx,
                })
            if event_sink:
                event_sink("agent_trace", {**entry, "index": idx})
        return local, local_results

    max_workers = min(len(groups), getattr(settings, "AGENT_EXEC_MAX_WORKERS", 4))
    executor = ThreadPoolExecutor(max_workers=max_workers)
    futures = {
        executor.submit(_worker_wrapper, lambda a=a, ix=idxs: run_group(a, ix)): (a, idxs)
        for a, idxs in groups
    }
    collected = []
    results = {}
    try:
        for fut in futures:
            local, local_results = fut.result()
            collected.extend(local)
            results.update(local_results)
    except LlmCancelled:
        for fut in futures:
            fut.cancel()
        executor.shutdown(wait=False, cancel_futures=True)
        merged = dict(collected)
        merged.update(skip_entries)
        flush(merged)
        raise
    finally:
        executor.shutdown(wait=True)

    merged = dict(collected)
    merged.update(skip_entries)
    flush(merged)
    return {
        "agent_trace": ctx["agent_trace"],
        "results": results,
        # UX3 降级聚合：随调用方（execute_plan / SSE 执行循环）下发前端展示
        "degradations": ctx.get("degradations") or [],
    }


def execute_plan(plan_steps, ctx, cancel_check=None):
    """按计划步骤委派子 agent（阶段四：按 agent 分组线程并发，同 agent 串行）。

    仅编排同步路径直接调用（approved_plan 重发 /parse 时）；SSE 执行循环复用
    `_run_parallel_delegation`（会额外做 execstate 游标 + confirm_factory 注入）。
    plan_steps: [{"agent": "vlm_vector", "task": "...", "inputs": {...}}, ...]
    ctx: 编排上下文（conversation_id/tif_path/module/params/region 等）。
    返回 {"agent_trace": [...], "results": {agent: task}, "degradations": [...]}。
    """
    return _run_parallel_delegation(plan_steps or [], (ctx or {}), cancel_check=cancel_check)


def generate_unified_reply(agent_trace, conversation, cancel_check=None):
    """Lead 生成自然语言统一回复（替代 build_result_text 模板直答）。

    agent_trace: execute_plan 返回的委派轨迹列表。
    返回自然语言回复字符串。
    """
    if not agent_trace:
        return "未执行任何委派步骤。"

    prompt = _lead_unified_reply_prompt(agent_trace)
    messages = [
        {"role": "system", "content": "你是遥感影像处理平台的智能助手，负责向用户汇报任务执行结果。请用中文简洁汇报。"},
        {"role": "user", "content": prompt},
    ]

    reply = _orchestrator_chat(messages, cancel_check=cancel_check)
    if reply:
        return reply

    # 降级：模板拼接
    parts = []
    for t in agent_trace:
        status = t.get("status", "?")
        agent = t.get("agent", "?")
        task = t.get("task", "")
        if status == "ok":
            summary = t.get("summary", "")
            parts.append(f"✓ {task}：{summary}")
        elif status == "degraded":
            err = t.get("error", "未知错误")
            parts.append(f"⚠ {task} 降级：{err}")
        elif status == "cancelled":
            parts.append(f"⊘ {task} 已取消")
        elif status == "skipped":
            parts.append(f"⊘ {task} 已跳过：{t.get('error', '')}")
    return "\n".join(parts) if parts else "任务执行完成。"