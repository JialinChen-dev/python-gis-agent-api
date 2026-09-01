"""Lead 主 Agent 编排引擎（plan §12.6/§12.5，阶段七）。

从 `llm_param/orchestrate.py` 迁移（§12.2）：`lead_decide`/`generate_plan`/`execute_plan`/
`_run_parallel_delegation`/`delegate_to_agent_executor`/`generate_unified_reply` 现居于此
（真相源）；`llm_param/orchestrate.py` 保留为兼容 re-export 垫层（旧 import 不破坏）。

§12 新增：
- **参数审核门 `param_gate`（§12.5）**：L0 确定性校验（schema/必填）→ L1 LLM 合理性
  复核 → 不通过生成修正指令直接回灌 llm_param 重新提取（≤ LEAD_PARAM_MAX_RETRY）→
  仍不通过带疑问转用户确认，不硬闯；
- **主循环 `run_main_loop`（§12.6）**：决策 → 参数门 → 执行 → 感知 → 收敛，循环直至
  Lead 判定精确或达 LEAD_MAX_ROUNDS（转人工）。

分层规则（plan §2）：Lead 属 `agents/` 可调 `tools/`、`util/`、`agents/`（注册表）。
`_SUB_AGENT_NAMES` 含 llm_param（§12.2 并入可委派目录，委派做单轮提取）。
"""
import json
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from django.conf import settings

from apps.agent.agents import get_agent
from apps.agent.util.llm_client import LlmCancelled, chat_completion

from ..llm_param.classify import VALID_INTENTS, _fallback_intent
from .prompts import (
    _lead_decide_system_prompt,
    _lead_decide_user_prompt,
    _lead_plan_system_prompt,
    _lead_plan_user_prompt,
    _lead_unified_reply_prompt,
    _param_audit_system_prompt,
    _param_audit_user_prompt,
    _converge_system_prompt,
    _converge_user_prompt,
    _lead_gate_system_prompt,
    _lead_gate_user_prompt,
    _lead_review_rerun_system_prompt,
    _lead_review_rerun_user_prompt,
)

logger = logging.getLogger(__name__)

# 可委派的子 agent 名（Lead 自身不可委派给自己；§12.2 llm_param 并入，做单轮提取）
_SUB_AGENT_NAMES = ("vlm_vector", "planner", "llm_param", "report")


def _log_progress(idx, action, cached):
    """动态勾画进度回调的**观测日志**：让 /stream 执行时，后端控制台直接可读
    「vlm_vector 正在一步步勾画」——cached 标记缓存回放。回调本身已由上层熔断。"""
    try:
        logger.info("[LIVE] vlm_vector 勾画进度 步#%s action=%s cached=%s",
                    idx, action, bool(cached))
    except Exception:  # noqa: BLE001 —— 观测日志失败绝不干扰事件流
        pass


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
    return getattr(settings, "LEAD_MODEL", None) \
        or getattr(settings, "AGENT_ORCHESTRATOR_MODEL", None) \
        or getattr(settings, "LLM_MODEL", None)


def _orchestrator_chat(messages, cancel_check=None, model=None):
    """用 Lead 编排模型发一条无工具 LLM 调用，返回 content 或 None。

    model：可显式覆盖（如 WORKFLOW_LEAD_GATE_MODEL 指定决策门专用模型）；
    缺省取 _orchestrator_model()。
    """
    from apps.agent.util.llm_client import LlmError

    model = model or _orchestrator_model()
    try:
        msg = chat_completion(
            messages, model=model, tools=None, tool_choice=None,
            cancel_check=cancel_check,
        )
        if not isinstance(msg, dict):
            return None
        return (msg.get("content") or "").strip() or None
    except LlmError as exc:
        logger.warning("Lead 编排模型调用失败: %s", exc)
        return None


def generate_plan(conversation, message, context, cancel_check=None):
    """Lead 生成委派计划（plan §8.2 计划循环）迁移自 llm_param。"""
    catalog = build_agents_catalog()
    if not catalog:
        return {"plan": "无需委派子智能体，直接解析参数。", "steps": [], "awaiting_approval": False}

    system_prompt = _lead_plan_system_prompt(catalog)
    user_prompt = _lead_plan_user_prompt(message, context)
    raw = _orchestrator_chat(
        [{"role": "system", "content": system_prompt},
         {"role": "user", "content": user_prompt}],
        cancel_check=cancel_check,
    )
    plan_data = _parse_plan_response(raw)
    if plan_data is None:
        logger.warning("Lead 计划生成失败，降级旧路径 parse")
        return {"plan": "计划生成失败，直接解析参数。", "steps": [], "awaiting_approval": False}

    requires = getattr(settings, "AGENT_PLAN_REQUIRE_APPROVAL", True)
    return {
        "plan": plan_data.get("plan", ""),
        "steps": plan_data.get("steps", []),
        "awaiting_approval": requires,
    }


def _parse_plan_response(raw):
    """从 LLM 响应中解析计划 JSON；失败返回 None（迁移自 llm_param）。"""
    if not raw:
        return None
    try:
        data = json.loads(raw)
        if isinstance(data, dict) and "steps" in data:
            return data
    except json.JSONDecodeError:
        pass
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
    """扫描文本中第一个平衡的顶层 JSON 对象子串（支持嵌套花括号），无则 None。"""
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
    """解析融合首轮决策响应；须含合法 intent，否则返回 None。"""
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


def _generic_plan_text(steps) -> str:
    """F2 兜底计划文案：模型未给出委派 steps 时，如实描述通用编排将执行的步骤。

    run_main_loop（§12.6）在有 TIF 时恒委派 planner（影像参数规划）+ vlm_vector
    （参照面精修），再由 Lead 直属 execute_algorithm 建任务；该文案与之对齐。
    """
    if steps:
        return "委派子智能体执行：" + " → ".join(
            f"{s.get('agent')}({s.get('task') or ''})" for s in steps
        )
    return "按通用编排执行：解析参数 → 影像参数规划(planner) → 参照矢量面精修(vlm_vector) → 算法执行"


def _lead_workflow_steps(module=None) -> list:
    """计划卡片展示用的完整工作流（类比 WorkflowTool 流水线），按模块 profile 裁剪委派阶段。

    仅用于前端展示，不驱动委派；真正的委派 steps 仍是 profile.delegates 对应 agent，
    算法执行由 Lead 直属兜底、审核由任务信号链自动闭环。全幅无参照模块（atmos/black/est_ph）
    去掉「影像参数规划」与「参照矢量面精修」阶段（Lead 直属直接执行）。
    """
    delegates = []
    if module:
        try:
            from ..llm_param.schemas import module_workflow_profile as _profile
            delegates = set(_profile(module).get("delegates") or [])
        except Exception:  # noqa: BLE001 —— profile 不可用回退全展示
            pass
    stages = [
        ("解析参数", "从对话提取算法模块、参照区域与参数", "lead"),
    ]
    if "planner" in delegates or not module:
        stages.append(("影像参数规划", "planner 依据影像元数据/直方图规划波段与阈值等", "planner"))
    if "vlm_vector" in delegates or not module:
        stages.append(("参照矢量面精修", "vlm_vector 用视觉大模型勾画/校正参照面", "vlm_vector"))
    stages += [
        ("执行算法任务", "Lead 直属创建并运行算法任务，产出结果", "lead"),
        ("结果审核与反馈", "任务完成后自动进入审核-反思闭环，并将结果反馈给你", "review"),
        ("生成报告（可选）", "结果就绪后你可一键生成 AI 报告（四段式）", "report"),
    ]
    return [
        {"stage": s, "desc": d, "agent": a}
        for (s, d, a) in stages
    ]


def lead_decide(message, module=None, context=None, tif_path=None, cancel_check=None):
    """Lead 融合首轮决策（plan §8.8：classify 并入 Lead），迁移并扩展。

    返回 {intent, reason?, notice?, plan?, steps?, awaiting_approval?}。LLM 失败 →
    _fallback_intent + notice。awaiting_approval 恒取 AGENT_PLAN_REQUIRE_APPROVAL。
    """
    catalog = build_agents_catalog()
    ctx = context or {}
    system_prompt = _lead_decide_system_prompt(catalog, ctx)
    user_prompt = _lead_decide_user_prompt(message, tif_path, ctx)

    raw = _orchestrator_chat(
        [{"role": "system", "content": system_prompt},
         {"role": "user", "content": user_prompt}],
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
    # F2：有 TIF 的 parse 检测需求恒进入计划确认（awaiting_approval=true）——
    # steps 为空时给「按通用编排」兜底计划（run_main_loop 内部恒委派 planner+vlm_vector，
    # 该计划如实反映即将执行的步骤）。无 TIF → 无委派，不弹计划。
    if tif_path:
        result["plan"] = decision.get("plan") or _generic_plan_text(steps)
        # 计划卡片展示完整工作流（类比流水线），明确计划必有结果 + 报告可选。
        # 传 module 使全幅无参照模块（est_ph 等）计划卡去掉规划/精修阶段。
        result["workflow"] = _lead_workflow_steps(module)
        result["awaiting_approval"] = bool(
            getattr(settings, "AGENT_PLAN_REQUIRE_APPROVAL", True)
        )
    else:
        result["awaiting_approval"] = False
    return result


# 各子 agent run() 的关键字参数白名单：LLM 计划 steps 的 inputs 常带自由字段
# （area_name/target_type/analysis_type 等），直接 **kw 透传会撞上 run() 不接受
# 的 kwargs → TypeError → 委派整体 ok:false。白名单过滤未知字段（不误伤既有流程）。
_AGENT_KW_WHITELIST = {
    # vlm_vector.run(*, module, tif_path, ref_gdf_4326, intent_text, max_steps, ...)
    "vlm_vector": {"module", "tif_path", "ref_gdf_4326", "intent_text",
                   "outline_instruction", "max_steps"},
    # planner.run(*, instruction, module, params, tif_path, conversation_id, intent_text,
    #             refine_result, ...)  —— refine_result=confirm_refine 已确认输出（区域信号）
    "planner": {"instruction", "module", "params", "tif_path", "conversation_id",
                "intent_text", "refine_result"},
    "llm_param": {"message", "module", "params", "history"},
    "report": {"task_id", "module"},
}

# 支持 confirm_handler 确认点的子 agent（委派时透传确认回调；report/review 无确认点）
_CONFIRM_HANDLER_AGENTS = {"vlm_vector", "planner", "llm_param"}


def _agent_extra_intent(agent_name, kw):
    """把 LLM 计划 steps inputs 的自由字段（area_name 等区域/目标语义）并入 intent_text。

    白名单外的字段不直接透传（防 TypeError）；其中含区域/目标语义的字段对
    vlm_vector 从零勾画、planner 规划有感知价值，拼进 intent_text 一并注入。
    """
    extra = []
    for k, v in (kw or {}).items():
        if not isinstance(v, str) or not v.strip():
            continue
        if k == "intent_text":
            continue
        if agent_name == "vlm_vector" and k in ("area_name", "areaname", "target_type", "name", "province"):
            extra.append(f"{k}={v.strip()}")
    return "；".join(extra)


def _normalize_module_key(candidate):
    """把 steps inputs.module（可能为中文 display name / lead_decide 语义改写）归一化为模块 key。

    问题来源：lead_decide 生成计划时把模块写成自然语言描述（如 clip_connectfunc →
    "水域连通性分析"），而非模块 key。模彳格的 key 会让 vlm_vector 参照解析、planner
    规划、以及任务 import 全部用错误的模块名 → 参考查询失败/降级、"后端算法未执行"。
    这里先做精确（key/label）对齐，再做子串/反向包含兜底；无法判定返回 None，由
    ctx.module（parse 阶段已确认的权威 key）兜底。与 llm_param.schemas.MODULES 同源。
    """
    from ..llm_param.schemas import MODULES

    if not isinstance(candidate, str):
        return None
    name = candidate.strip()
    if not name:
        return None
    for m in MODULES:
        if name == m["key"]:
            return m["key"]
    for m in MODULES:
        if name == (m.get("label") or ""):
            return m["key"]
    for m in MODULES:
        hay = f"{m['key']} {m.get('label', '')} {m.get('desc', '')}"
        if name in hay:
            return m["key"]
    for m in MODULES:
        if m["key"] in name or (m.get("label") and m["label"] in name):
            return m["key"]
    return None


def _resolve_agent_inputs(agent_name, inputs, ctx):
    """组装子 agent 入参：inputs + 上下文补全（迁移自 llm_param + llm_param extractor）。

    LLM 计划 steps 的 inputs 常含自由字段（area_name/target_type/analysis_type 等），
    这些字段不直接透传（白名单过滤防 run() TypeError），区域/目标语义并入 intent_text
    供 vlm_vector 从零勾画与 planner 规划感知（见 _agent_extra_intent）。
    """
    kw = dict(inputs or {})
    # 模块 key 权威真源：ctx.module（parse 阶段已确认）优先；ctx 缺失才归一化 steps 的
    # candidate（可能是中文名）。确保下游拿到 key，避免 vlm_vector/planner/execute 用错模块名。
    module = ctx.get("module") or _normalize_module_key(kw.get("module"))
    if module:
        kw["module"] = module
    if "tif_path" in ctx and not kw.get("tif_path") and agent_name in ("vlm_vector", "planner"):
        kw["tif_path"] = ctx["tif_path"]
    if agent_name == "planner":
        if "conversation_id" in ctx and not kw.get("conversation_id"):
            kw["conversation_id"] = ctx["conversation_id"]
        if "params" in ctx and not kw.get("params"):
            kw["params"] = ctx["params"]
        # §3.1 planner 感知用户原始需求：节点 inputs 里已带则保留，否则回退 ctx 的 message/intent_text
        if "intent_text" not in kw:
            kw["intent_text"] = (
                ctx.get("intent_text")
                or ctx.get("message")
                or (kw.get("params") or {}).get("_intent")
            )
    if agent_name == "vlm_vector":
        if "ref_gdf_4326" not in kw:
            kw["ref_gdf_4326"] = _resolve_ref_gdf(module, kw, ctx)
        # 问题 1：确保用户意图/勾画目标到达 vlm_vector（计划委派、todo、SSE 三路统一）。
        # 缺省回退 ctx 的 message/intent_text（planner 已回填、vlm 原本缺失）。
        if "intent_text" not in kw:
            kw["intent_text"] = ctx.get("intent_text") or ctx.get("message")
        # 确定性注入「要勾画什么」（outlines.outline_instruction）：Lead 告知 vlm 无参照
        # 时从零勾画的目标，零额外 LLM 轮次（提示词注入，不直接对话）。
        if "outline_instruction" not in kw:
            from apps.foundation.geo.outlines import outline_instruction
            kw["outline_instruction"] = outline_instruction(module, kw.get("intent_text"))

    # ---- 白名单过滤：未知字段不直接透传（防 run() TypeError），区域语义并入 intent_text ----
    whitelist = _AGENT_KW_WHITELIST.get(agent_name)
    if whitelist is not None:
        extra = _agent_extra_intent(agent_name, kw)
        kw = {k: v for k, v in kw.items() if k in whitelist}
        if extra and agent_name in ("vlm_vector", "planner"):
            existing = (kw.get("intent_text") or "").strip()
            kw["intent_text"] = f"{existing}\n{extra}".strip() if existing else extra
    return kw


def _resolve_ref_gdf(module, kw, ctx):
    """查询 vlm_vector 的参照面 GDF；无模块/无 model_type/查询失败返回 None。

    查询做**逐级放宽**的语义兜底（LLM 提取的区域名如"永定河"在参照库中未必逐字
    命中，参照库常仅含单省数据）：
      1) 精确：province+area_name 原值查（逐字精确匹配，红线语义不变）；
      2) 候选归一化：province/area_name 各自对候选库归一化（全角/空白/后缀/包含）
         匹配后查；
      3) 影像范围相交：丢弃区域过滤，仅按 model_type + 与影像范围相交查
         ——单省参照库时"永定河→北京河流参照"经此命中（用户语义推断省兜底）；
      4) 全失败 → None（vlm_vector 走从零勾画）。
    """
    if not module:
        return None
    try:
        from apps.foundation.geo.ref_vector import (
            REF_MODEL_TYPES, normalize_ref_value, query_ref_candidates, query_ref_vector,
        )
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

    def _try(_province, _area_name):
        try:
            return query_ref_vector(model_type, _province, _area_name, tif_path)
        except Exception:  # noqa: BLE001 —— 该档未命中，继续放宽
            return None

    # 1) 精确
    gdf = _try(province, area_name)
    if gdf is not None:
        return gdf
    logger.info(
        "委派 vlm_vector 参照面精确查询未命中（province=%r, area_name=%r），尝试候选归一化",
        province, area_name,
    )

    # 2) 候选归一化（province/area_name 各自对候选库匹配）
    try:
        cands = query_ref_candidates(model_type=model_type)
        if cands.get("provinces") or cands.get("names"):
            p2 = normalize_ref_value(province, cands.get("provinces") or []) if province else None
            n2 = normalize_ref_value(area_name, cands.get("names") or []) if area_name else None
            if p2 or n2:
                gdf = _try(p2, n2)
                if gdf is not None:
                    logger.info("参照面候选归一化命中: province=%r, area_name=%r", p2, n2)
                    return gdf
    except Exception as exc:  # noqa: BLE001 —— 候选查询失败不阻断委派
        logger.warning("委派 vlm_vector 参照面候选查询失败: %s", exc)

    # 3) 影像范围相交（单省参照库时"永定河→北京河流参照"经此命中）
    gdf = _try(None, None)
    if gdf is not None:
        logger.info(
            "参照面按影像范围相交命中（model_type=%r，丢弃区域过滤）",
            model_type,
        )
        return gdf
    logger.warning("委派 vlm_vector 参照面全部查询失败，走从零勾画")
    return None


def delegate_to_agent_executor(args, ctx):
    """DelegateToAgentTool 的 executor（构造注入），迁移自 llm_param。"""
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
    trace_entry = {"agent": agent_name, "task": task, "status": "started", "started_at": started}
    trace_list.append(trace_entry)

    try:
        kw = _resolve_agent_inputs(agent_name, inputs, ctx)

        if agent_name == "planner" and not kw.get("instruction"):
            kw["instruction"] = "execute" if any(w in task for w in ("执行", "execute")) else "plan"

        if agent_name == "vlm_vector" and ctx.get("event_sink"):
            # 动态勾画缩略图：把 SSE event_sink 包成 vlm_vector 的逐帧进度回调。
            # worker 线程内 outbox.put 线程安全；回调内部已 guard 异常不断工具循环。
            _es = ctx.get("event_sink")
            _idx = ctx.get("_step_index")
            kw["progress_callback"] = lambda snap: (_es(
                "vector_progress", {"index": _idx, **snap}),
                _log_progress(_idx, snap.get("action"), snap.get("cached")))
            kw["cancel_check"] = cancel_check

        if cancel_check or confirm_handler:
            # confirm_handler 仅对支持它的子 agent 透传（report/review 无确认点，
            # 硬传会 TypeError → 委派整体降级）。cancel_check 全支持。
            if agent_name in _CONFIRM_HANDLER_AGENTS:
                kw["confirm_handler"] = confirm_handler
            kw["cancel_check"] = cancel_check
            result = agent.run(**kw)
        else:
            result = agent.run(**kw)
        elapsed = round(time.time() - started, 2)

        trace_entry.update({
            "status": "ok",
            "elapsed": elapsed,
            "summary": _extract_summary(agent_name, result),
        })
        # 执行参数回传：vlm_vector 的精修/勾画面（refined_polygons）与 planner 的
        # 规划参数（plan_params）须随 trace 进执行层（_run_loop Lead 直属执行兜底），
        # 否则 vlm_vector 从零勾画的区域永远到不了算法（缺参照面 / 缺 province）。
        if agent_name == "vlm_vector" and isinstance(result, dict) and result.get("refined_polygons"):
            trace_entry["refined_polygons"] = result["refined_polygons"]
        # Q2 独立 VLM 合规判定结果随 trace 下行：Lead 把判定结论透传给前端/执行层。
        # 判不可用（degraded）或有 miss/overdraw/empty（重精修后仍不合格）→ 追加 notice，
        # 与「降级必须用户同意」红线一致，让下游知道勾画面需人工复核。
        if agent_name == "vlm_vector" and isinstance(result, dict) and result.get("conformance"):
            conformance = result["conformance"]
            trace_entry["conformance"] = conformance
            verdict = conformance.get("verdict")
            if conformance.get("degraded") or verdict in ("miss_target", "overdraw", "empty"):
                reason = conformance.get("reason") or conformance.get("error") or f"勾画面判定：{verdict}"
                ctx.setdefault("degradations", []).append({
                    "agent": "vlm_vector",
                    "task": task,
                    "reason": f"勾画面合规判定：{reason}"[:300],
                    "impact": "勾画面未经合规判定通过，需人类确认门人工复核",
                })
        if agent_name == "planner" and isinstance(result, dict) and result.get("plan_params"):
            trace_entry["plan_params"] = result["plan_params"]
        # 参数提取结果（llm_param 委派步骤）：把提取出的模块与参数回写 trace，
        # 供前端执行循环卡片展示「agent 参数提取结果」（否则仅 summary=完成 缺参数）
        if agent_name == "llm_param" and isinstance(result, dict):
            if result.get("module"):
                trace_entry["module"] = result.get("module")
            if result.get("params"):
                trace_entry["params"] = result.get("params")
        if isinstance(result, dict) and (result.get("degraded") or result.get("skipped")):
            ctx.setdefault("degradations", []).append({
                "agent": agent_name,
                "task": task,
                "reason": str(result.get("reason") or result.get("error") or "降级/跳过")[:300],
                "impact": "该步骤结果不可作为最终依据（降级路径）",
            })
        return {"ok": True, "result": result}
    except LlmCancelled:
        trace_entry.update({"status": "cancelled", "elapsed": round(time.time() - started, 2)})
        raise
    except Exception as exc:  # noqa: BLE001 — 单步失败不中断
        elapsed = round(time.time() - started, 2)
        logger.warning("委派 %s 失败: %s", agent_name, exc)
        trace_entry.update({"status": "degraded", "elapsed": elapsed, "error": str(exc)})
        return {"ok": False, "error": str(exc)}


def _extract_summary(agent_name, result):
    """从子 agent 结果中提取一句话摘要（迁移自 llm_param）。"""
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
    """保序分组：同 agent 步骤合并为一组（保留原步骤 index）。"""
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
    """线程 worker 装饰器：入口 + finally 都归还 Django DB 连接。"""
    from django.db import close_old_connections

    close_old_connections()
    try:
        return fn()
    finally:
        close_old_connections()


def _run_parallel_delegation(steps, ctx, *, cancel_check=None, event_sink=None,
                             confirm_factory=None, skip_indices=None):
    """并行委派核心（§8.8 通用线程池）：按 agent 分组、组间并发（迁移自 llm_param）。"""
    skip = set(skip_indices or ())
    ctx = dict(ctx)
    ctx.setdefault("agent_trace", [])

    max_rounds = getattr(settings, "AGENT_DELEGATE_MAX_ROUNDS", 3)
    plan_steps = list(steps or [])[:max_rounds]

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
        for idx in sorted(merged):
            ctx["agent_trace"].append({**merged[idx], "index": idx})

    groups = _plan_steps_grouped(plan_steps, skip)
    if not groups:
        flush(skip_entries)
        return {"agent_trace": ctx["agent_trace"], "results": {}}

    def run_group(agent_name, indices):
        local, local_results = [], {}
        for idx in indices:
            step = plan_steps[idx]
            if cancel_check is not None and cancel_check():
                raise LlmCancelled("用户已停止执行循环")
            task = step.get("task", "")
            a = step.get("agent", "")
            if event_sink:
                event_sink("agent_started", {"agent": a, "task": task, "index": idx})
            step_ctx = dict(ctx)
            step_ctx["agent_trace"] = []
            handler = confirm_factory(a, idx) if confirm_factory else None
            if handler is not None:
                step_ctx["confirm_handler"] = handler
            step_ctx["cancel_check"] = cancel_check
            # SSE 实时事件透传（动态勾画缩略图）：子 agent 内部逐帧快照经 event_sink 推前端
            if event_sink:
                step_ctx["event_sink"] = event_sink
            step_ctx["_step_index"] = idx
            out = delegate_to_agent_executor(
                {"agent": a, "task": task, "inputs": step.get("inputs") or {}},
                step_ctx,
            )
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
        "degradations": ctx.get("degradations") or [],
    }


def execute_plan(plan_steps, ctx, cancel_check=None):
    """按计划步骤委派子 agent（阶段四：按 agent 分组线程并发，同 agent 串行）。"""
    return _run_parallel_delegation(plan_steps or [], (ctx or {}), cancel_check=cancel_check)


def generate_unified_reply(agent_trace, conversation, cancel_check=None):
    """Lead 生成自然语言统一回复（替代 build_result_text 模板直答）。"""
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

    parts = []
    for t in agent_trace:
        status = t.get("status", "?")
        agent = t.get("agent", "?")
        task = t.get("task", "")
        if status == "ok":
            summary = t.get("summary", "")
            parts.append(f"✓ {task}：{summary}")
        elif status == "degraded":
            parts.append(f"⚠ {task} 降级：{t.get('error', '未知错误')}")
        elif status == "cancelled":
            parts.append(f"⊘ {task} 已取消")
        elif status == "skipped":
            parts.append(f"⊘ {task} 已跳过：{t.get('error', '')}")
    return "\n".join(parts) if parts else "任务执行完成。"


# ================= §12.5 参数审核门 =================
def param_gate(module, params, message, *, conversation_id=None, tif_path=None,
               cancel_check=None, max_retry=None):
    """Lead 监督的参数审核-修正循环（§12.5，执行前置门，不通过不执行）。

    - L0：模块 schema 白名单 + 必填字段 + 参照候选值域校验（复用 validate.py）；
    - L1：Lead LLM 读提取结果 + 用户原话判断准确/完整/冲突；
    - 不准确 → 生成修正指令作为新消息直接回灌 llm_param 重新提取
      （注入：上轮提取结果 + 修正指令 + 已确认参数继承）；
    - 循环 ≤ LEAD_PARAM_MAX_RETRY；仍不准确 → 带疑问转用户确认（不硬闯）。

    返回 {"module", "params", "audit": [audit_records], "resolved": bool,
          "pending_question": {"question", "options"}|None}。任何 LLM 失败 → 降级接受
    当前参数（不阻断）；LlmCancelled 上抛。
    """
    from ..llm_param.agent import extract_single_shot
    from ..llm_param.validate import validate_params
    from ..llm_param.schemas import module_schema

    max_retry = max_retry or getattr(settings, "LEAD_PARAM_MAX_RETRY", 2)
    audit = []
    current_params = dict(params or {})
    current_module = module
    carry = {"module": module, "params": params or {}}

    for attempt in range(max_retry + 1):
        # ---- L0 确定性校验（零 LLM）----
        errs = validate_params(current_module, current_params) if current_module else \
            {"_module": ["未选择模块"]}
        missing = [
            f for f in (module_schema(current_module).get("required") or [])
            if current_params.get(f) in (None, "", [])
        ] if current_module else []
        if errs or missing:
            audit.append({"stage": f"L0-{attempt}", "ok": False,
                          "errors": dict(errs or {}), "missing": missing,
                          "action": "re-extract"})
            # 直接回灌重新提取
            result = extract_single_shot(
                message, module=current_module,
                prev_module=carry.get("module"), prev_params=carry.get("params"),
                conversation_id=conversation_id, tif_path=tif_path, cancel_check=cancel_check,
            )
            current_module = result.get("module") or current_module
            current_params = result.get("params") or {}
            carry = {"module": current_module, "params": current_params}
            continue

        # ---- L1 LLM 合理性审核 ----
        if not message or not module_schema(current_module):
            # 无原话 / 无 schema 无从复核 → 接受
            audit.append({"stage": f"L1-{attempt}", "ok": True, "action": "accept",
                          "reason": "无原话或模块无 schema，跳过 L1"})
            break
        verdict = _l1_audit(current_module, current_params, message, cancel_check=cancel_check)
        audit.append({"stage": f"L1-{attempt}", **verdict})
        if verdict.get("verdict") in ("ok", None):
            break  # ok 或 LLM 失败（降级接受）→ 通过
        assert verdict["verdict"] in ("revise", "reject")
        revision = verdict.get("revision") or {}
        hint = verdict.get("reason") or "参数不准确"
        if verdict["verdict"] == "revise" and revision:
            # 采纳 LLM 修正
            current_params = {**current_params, **revision}
            errs = validate_params(current_module, current_params) if current_module else {}
            if not errs:
                audit.append({"stage": f"apply-{attempt}", "ok": True,
                              "action": "apply_revision", "revision": revision})
                break
        # revise 未产生可用修正 / reject → 回灌 llm_param 重新提取
        result = extract_single_shot(
            message, module=current_module,
            prev_module=carry.get("module"), prev_params=carry.get("params"),
            conversation_id=conversation_id, tif_path=tif_path, cancel_check=cancel_check,
            revision_note=f"{hint}；如需修正请按 {hint} 调整后重新提取参数。",
        )
        current_module = result.get("module") or current_module
        current_params = result.get("params") or {}
        carry = {"module": current_module, "params": current_params}

    errs_final = validate_params(current_module, current_params) if current_module else \
        {"_module": ["未选择模块"]}
    # L1 记录以 verdict 记录结论（ok/None=接受，revise/reject=不通过）；
    # "apply-" 记录以 ok 记录被采纳的 LLM 修正。任一接受路径落地且最终参数合法 → resolved。
    resolved = not bool(errs_final) and any(
        (a.get("stage", "").startswith("L1") and a.get("verdict") in ("ok", None))
        or (a.get("stage", "").startswith("apply") and a.get("ok"))
        for a in audit
    ) if audit else True

    # 缺失字段（供调用方转用户补参）：schema 必填 + 语义必填中当前参数为空的字段
    missing_fields = []
    if current_module:
        try:
            from ..llm_param.schemas import module_required_fields
            missing_fields = [
                f for f in module_required_fields(current_module)
                if current_params.get(f) in (None, "", [])
            ]
        except Exception:  # noqa: BLE001 —— schema 不可用不阻断门控结论
            missing_fields = []

    return {
        "module": current_module,
        "params": current_params,
        "audit": audit,
        "resolved": resolved,
        "errors": errs_final,
        "missing_fields": missing_fields,
        "pending_question": None,
    }


def _l1_audit(module, params, message, cancel_check=None):
    """Lead L1 参数合理性审核：读提取结果 + 用户原话 → {"verdict", "revision", "reason"}。

    LLM 失败 → 降级返回 {"verdict": None}（接受当前参数，不阻断主链路）。
    """
    system_prompt = _param_audit_system_prompt(module, params, message)
    user_prompt = _param_audit_user_prompt(module, params, message)
    raw = _orchestrator_chat(
        [{"role": "system", "content": system_prompt},
         {"role": "user", "content": user_prompt}],
        cancel_check=cancel_check,
    )
    data = _parse_json_dict(raw)
    if not data or data.get("verdict") not in ("ok", "revise", "reject"):
        logger.warning("Lead L1 参数审核失败，降级接受当前参数")
        return {"verdict": None, "reason": "L1 审核不可用，降级接受"}
    return {
        "verdict": data.get("verdict"),
        "revision": data.get("revision") if isinstance(data.get("revision"), dict) else {},
        "reason": data.get("reason") or "",
    }


def _parse_json_dict(raw):
    """解析 LLM 输出的顶层 JSON dict；失败返回 None。"""
    if not raw:
        return None
    try:
        data = json.loads(raw)
        return data if isinstance(data, dict) else None
    except json.JSONDecodeError:
        obj = _first_json_object(raw) if isinstance(raw, str) else None
        if obj:
            try:
                data = json.loads(obj)
                return data if isinstance(data, dict) else None
            except json.JSONDecodeError:
                return None
    return None


# ================= Lead 节点决策门（workflow decision 节点）=================
def run_lead_gate(node_label, summary_text, *, targets=None, retry_budget_left=0,
                  cancel_check=None):
    """Lead 读节点结果摘要 → 决策门 {action, target?, feedback?, question?, options?, reason?}。

    - 失败/非法响应 → 降级默认 `{"action": "continue", "reason": "Lead 决策不可用"}`（不因人
      机门失效阻断流水线）；
    - LlmCancelled 上抛（交给 workflow 取消语义）。
    """
    from apps.agent.util.llm_client import LlmError

    targets = list(targets or [])
    system_prompt = _lead_gate_system_prompt(node_label, targets)
    user_prompt = _lead_gate_user_prompt(node_label, summary_text or "（无摘要）",
                                         max(0, retry_budget_left))
    gate_model = getattr(settings, "WORKFLOW_LEAD_GATE_MODEL", None)
    try:
        raw = _orchestrator_chat(
            [{"role": "system", "content": system_prompt},
             {"role": "user", "content": user_prompt}],
            cancel_check=cancel_check, model=gate_model,
        )
    except LlmError as exc:
        logger.warning("Lead 节点决策调用失败，降级 continue: %s", exc)
        return {"action": "continue", "reason": f"Lead 决策不可用：{exc}"}
    data = _parse_json_dict(raw)
    if not data or not isinstance(data.get("action"), str):
        logger.warning("Lead 节点决策解析失败，降级 continue")
        return {"action": "continue", "reason": "Lead 决策不可用"}
    return data


def lead_rerun_decision(task, review, *, round_no=1, cancel_check=None):
    """Lead 审核-重跑决策（关键评定专家；非 workflow 信号链与 Lead 循环共用）。

    读 review agent 输出的纯文本审核摘要（verdict/triggers/suggestions/convergence）
    + 当前任务参数 → Lead 裁决：
      {action: "rerun"|"accept", grade, meets_minimum, reason, optimization,
       params_delta, conclusion}。

    - **rerun 必须有意义**：Lead 必须同时给出 reason（重跑原因）与 optimization
      （本轮优化/修正什么），params_delta 只列需要变化的键（不输出 bbox/经纬度——
      它看不到影像地理范围）；拿不出具体优化点 → 一律 accept（写明遗留问题），
      绝不空转烧 token（Q8/Q11 落地口径）；
    - **accept 也必给 grade/meets_minimum/conclusion**：结果分级 + 是否满足最低限度
      （v3 §10.7 最低交付标准 = **整体达成度语义**：大体合理、错误率低，主观 ~85%+ 即达标；
      不再用「无硬底线 + 软统计异常预算内」的确定性公式——v2 预算制已弃用）为报告/审计留证据；
    - **唯一硬底线 R01（产物文件缺失，系统级）**：由 review_task / lead_review_gate 在调本函数
      前已直接转人工，本函数**不处理 R01**（不裁决、不吞）；
    - **空面（R02）必须严谨归因**：先看审核摘要中的空面归因证据（`empty_attribution`：
      合理空/异常空/无法归因）——合理空（影像无目标）→ accept 并写明「建议用户确认/换图」；
      异常空 → 仅当有可落地 params_delta 才 rerun；无法归因 → 不得自行假定合理空，转用户；
    - 软统计/视觉软异常并入整体达成度考量，不单独否决；失败/非法响应 → 降级 accept
      （不自动重跑、绝不抛、绝不卡停，由用户定夺）。
    """
    from apps.agent.util.llm_client import LlmError

    summary = _review_summary_text(task, review)
    system_prompt = _lead_review_rerun_system_prompt()
    user_prompt = _lead_review_rerun_user_prompt(
        task.module, round_no,
        int(getattr(settings, "REVIEW_MAX_ROUNDS", 3)),
        summary, task.params or {},
    )
    try:
        raw = _orchestrator_chat(
            [{"role": "system", "content": system_prompt},
             {"role": "user", "content": user_prompt}],
            cancel_check=cancel_check,
            model=getattr(settings, "REVIEW_LEAD_MODEL", None) or None,
        )
    except LlmError as exc:
        logger.warning("Lead 审核重跑决策不可用，降级 accept: %s", exc)
        return {"action": "accept", "grade": "中", "meets_minimum": True,
                "reason": f"Lead 决策不可用：{exc}", "optimization": "",
                "params_delta": {}, "conclusion": "Lead 决策不可用，按可接受处理（请人工复核）"}
    data = _parse_json_dict(raw)
    if not data or data.get("action") not in ("rerun", "accept"):
        logger.warning("Lead 审核重跑决策解析失败，降级 accept")
        return {"action": "accept", "grade": "中", "meets_minimum": True,
                "reason": "Lead 决策解析失败，按可接受处理", "optimization": "",
                "params_delta": {}, "conclusion": "Lead 决策解析失败，按可接受处理（请人工复核）"}
    data.setdefault("grade", "中")
    data.setdefault("meets_minimum", True)
    data.setdefault("params_delta", {})
    data.setdefault("optimization", "")
    data.setdefault("conclusion", "")
    if not isinstance(data["params_delta"], dict):
        data["params_delta"] = {}
    return data


def _review_summary_text(task, review):
    """把 review dict 压成纯文本摘要（Lead 决策只读文本，几百 token，不重复看图）。"""
    review = dict(review or {})
    parts = [f"verdict={review.get('verdict')}"]
    if review.get("reason"):
        parts.append(f"reason={review['reason']}")
    triggers = review.get("triggers") or []
    for t in triggers[:5]:
        if not isinstance(t, dict):
            continue
        parts.append(
            f"trigger:{t.get('rule_id')}({t.get('severity')}) {t.get('name') or ''}"
            + (f" ev={t.get('evidence') or ''}" if t.get("evidence") else "")
        )
    suggs = [
        s for s in (review.get("suggestions") or []) if isinstance(s, dict) and s.get("action")
    ]
    for s in suggs[:3]:
        target = s.get("target") or ""
        action = s.get("action") or ""
        if s.get("value") is not None:
            parts.append(f"suggestion:{target}={s.get('value')}({action})")
        else:
            parts.append(f"suggestion:{target}({action})")
    conv = review.get("convergence") or {}
    if conv.get("score") is not None:
        parts.append(f"score={conv['score']}")
        if conv.get("trend"):
            parts.append(f"trend={conv['trend']} delta={conv.get('score_delta')}")
    return "；".join(parts) or "（无审核摘要）"


# ================= §12.6 主循环 =================
def run_main_loop(message, module, params, tif_path, conversation_id, *,
                  event_sink=None, confirm_factory=None, cancel_check=None,
                  max_rounds=None, lead_executor=None):
    """Lead 主循环：决策-执行-感知-收敛（同步路径；SSE 复用其感知/收敛核心）。

    - 决策：lead_decide（首轮已由 LeadAgent 完成）；这里执行给定 todo；
    - 执行：委派子 agent（_run_parallel_delegation）+ Lead 直属 execute_algorithm/http_request；
    - 感知：构造任务后 query_task/触发 review，聚成纯文本感知摘要；
    - 收敛：Lead LLM 读感知摘要 → precise 结束 / 不精确再循环；
    - 达 LEAD_MAX_ROUNDS 仍不收敛 → 强制结束 + 转人工 notice。

    返回 {agent_trace, loop_history, perceived, converge, degradations}。LlmCancelled 上抛。
    """
    max_rounds = max_rounds or getattr(settings, "LEAD_MAX_ROUNDS", 3)
    lead_executor = lead_executor or _execute_lead_direct
    agent_trace_all: list = []
    loop_history: list = []
    degradations: list = []
    perceived = None
    converge = None

    for round_no in range(1, max_rounds + 1):
        if cancel_check is not None and cancel_check():
            raise LlmCancelled("用户已停止主循环")
        if event_sink:
            event_sink("loop_round", {"round": round_no, "max_rounds": max_rounds,
                                      "todo": {"module": module, "params": params}})

        # ---- 执行：委派子 agent（vlm_vector/planner）+ Lead 直属动作 ----
        ctx = {
            "conversation_id": conversation_id,
            "tif_path": tif_path,
            "module": module,
            "params": params,
            # §3.1 planner 感知用户原始需求（一并于 todo / 委派时注入）
            "message": message,
            "intent_text": message,
        }
        todo = _build_todo(round_no, module, params, tif_path, message)
        step_out = _run_parallel_delegation(
            todo, ctx, cancel_check=cancel_check,
            event_sink=event_sink, confirm_factory=confirm_factory,
        )
        agent_trace_all.extend(step_out.get("agent_trace") or [])
        degradations.extend(step_out.get("degradations") or [])

        # Lead 直属 execute_algorithm（若无子 agent 承担执行）
        direct = lead_executor(module, params, tif_path, ctx,
                               cancel_check=cancel_check, round_no=round_no)
        if direct is not None:
            ctx.setdefault("lead_direct", []).append(direct)
            if isinstance(direct, dict) and (direct.get("degraded") or direct.get("skipped")):
                degradations.append({
                    "agent": "lead", "task": "主循环直属执行",
                    "reason": str(direct.get("reason") or direct.get("error") or "降级/跳过")[:300],
                    "impact": "该步骤结果不可作为最终依据（降级路径）",
                })

        # ---- 感知：产出任务则查询/触发 review，聚成纯文本摘要（Lead 不重复看图）----
        perceived = _perceive(ctx, direct)
        if event_sink:
            event_sink("perceiving", {"round": round_no, "perceived": perceived})

        # ---- 收敛：Lead LLM 读感知摘要 ----
        converge = _converge(round_no, perceived, cancel_check=cancel_check)
        loop_history.append({
            "round": round_no,
            "todo": {"module": module, "params": params},
            "perceived": perceived,
            "precise": bool(converge["precise"]),
            "reason": converge["reason"],
        })
        if converge["precise"]:
            break

    if converge and not converge["precise"]:
        degradations.append({
            "agent": "lead", "task": "主循环",
            "reason": f"达 {max_rounds} 轮仍不收敛，强制结束转人工",
            "impact": "结果未经收敛确认，转人工终审",
        })

    return {
        "agent_trace": agent_trace_all,
        "loop_history": loop_history,
        "perceived": perceived,
        "converge": converge,
        "degradations": degradations,
        "lead_direct": ctx.get("lead_direct") or [],
    }


def _build_todo(round_no, module, params, tif_path, message=None):
    """构建本轮执行 todo：按模块工作流 profile 委派 planner/vlm_vector。

    - delegates 由 `module_workflow_profile(module)` 决定（all 模块除 sea_ea）：
      结果模块（leg_ena/leg_occupy/vgt/water）→ planner+vlm；参照无规划参数模块
      （clip/forest/leg_tsm）→ 仅 vlm；全幅无参照模块（atmos/black/est_ph）→ 无委派，
      Lead 直属 execute_algorithm 承担执行。
    - 无 TIF / 无模块 → 空 todo。
    """
    todo = []
    has_tif = bool(tif_path)
    if has_tif:
        from ..llm_param.schemas import module_workflow_profile as _profile
        delegates = _profile(module).get("delegates") or []
        if "planner" in delegates and get_agent("planner") is not None:
            todo.append({
                "agent": "planner", "task": "AI 参数规划",
                "inputs": {"module": module, "instruction": "plan",
                           "params": params, "tif_path": tif_path,
                           "conversation_id": None,
                           "intent_text": message},
            })
        if "vlm_vector" in delegates and get_agent("vlm_vector") is not None:
            todo.append({
                "agent": "vlm_vector", "task": "参照矢量面精修",
                # 问题 1：把用户原始需求传给 vlm_vector（经 _resolve_agent_inputs 会再
                # 回填 intent + 注入 outline_instruction，告知无参照时从零勾画什么）
                "inputs": {"module": module, "intent_text": message},
            })
    return todo[:getattr(settings, "AGENT_DELEGATE_MAX_ROUNDS", 3)]


def _execute_lead_direct(module, params, tif_path, ctx, *, cancel_check=None, round_no=1):
    """Lead 直属 execute_algorithm：合并参数创建任务（通过注册表工具）。

    无模块 → 返回 None（未执行）；执行失败 → {"error", "degraded": True}。
    """
    if not module:
        return None
    from ...tools import get_tool

    tool = get_tool("execute_algorithm")
    if tool is None:
        return {"skipped": True, "degraded": True,
                "reason": "execute_algorithm 工具未注册，未执行算法"}
    if not tif_path:
        return {"skipped": True, "degraded": True,
                "reason": "缺少输入影像（TIF），无法执行算法"}
    result = tool.run(
        {"module": module, "params": params},
        # _lead_owned：Lead 直属执行产物标记为编排自有 → 后台 review 信号跳过 auto_rerun，
        # 由可见的 lead_review_loop 单点审核（防「后台不可见子任务链」与编排双跑）。
        # tif_paths：全量时相路径（双时相/多时相）供 input_files 收全量；缺省回退单张主影像。
        {"module": module, "tif_path": tif_path, "_lead_owned": True,
         "tif_paths": (ctx or {}).get("tif_paths") or []},
    )
    if result.get("error"):
        result["degraded"] = True
    return result


def _perceive(ctx, direct):
    """感知：产出任务则查询/触发 review，聚成纯文本感知摘要（§12.6 ④）。

    同步路径不强依赖 Celery 信号链：直接构造任务后调用 run_task_review_impl
    （auto_rerun=False，仅取审核摘要）。审核/VLM 失败回退规则结论。
    返回 {"task_id", "status", "review"}——纯文本，Lead 决策不重复看图。
    """
    direct = direct or {}
    task_id = direct.get("task_id")
    if not task_id:
        return {"note": "本轮未产出算法任务（可能仅委派精修/规划）"}
    perception = {
        "task_id": task_id,
        "status": direct.get("status"),
        "review": None,
    }
    try:
        from apps.foundation.models import TaskResult
        from apps.agent.tasks.review import run_task_review_impl

        task = TaskResult.objects.filter(pk=task_id).first()
        if task is None:
            return {**perception, "review": {"error": "任务不存在"}}
        task, _review = run_task_review_impl(task_id, auto_rerun=False)
        rd = task.review_data if task else None
        perception["review"] = {
            "verdict": (rd or {}).get("verdict") if isinstance(rd, dict) else None,
            "score": (rd or {}).get("score") if isinstance(rd, dict) else None,
            "suggestions": [
                {"target": s.get("target"), "action": s.get("action"), "source": s.get("source")}
                for s in ((rd or {}).get("suggestions") or [])
            ][:5] if isinstance(rd, dict) else [],
            "conclusion": (task.result_data or {}).get("conclusion") if task else None,
        }
    except Exception as exc:  # noqa: BLE001 —— 感知/审核失败不阻断主循环
        perception["review"] = {"error": f"审核不可用：{exc}"}
    return perception


def _converge(round_no, perceived, cancel_check=None):
    """收敛判定：Lead LLM 读纯文本感知摘要 → {"precise", "reason"}。

    **token 策略（成本最低，§12.6）**：L0 规则 0 token 先行——无任务/无 review 或
    review 无异常证据 → 直接 precise（强证据 pass 无异议）；仅 review 出现 fail/triggers
    或感知含降级时才调一次收敛 LLM。Lead 决策全程纯文本，不重复看图。
    """
    rd = (perceived or {}).get("review") or {}
    verdict = rd.get("verdict")
    # 无 review（无任务/审核不可用）→ 视为无需迭代即结束（L0 0 token）
    if verdict is None:
        return {"precise": True, "reason": "无感知异常证据，判定完成"}
    if verdict in ("pass", "reviewed", "ok"):
        # 审核通过 → 强证据，Lead 无异议即结束
        return {"precise": True, "reason": "审核通过，结果精确（暂无异议）"}
    if verdict in ("fail", "rejected", "not_meet", "pending_review"):
        triggers = rd.get("triggers") or []
        if not triggers and verdict in ("pending_review",):
            # 转人工态但无明确 trigger → 交由人工，不无限自循环
            return {"precise": True, "reason": "已转人工终审，主循环结束"}
        # 调一次收敛 LLM（带 trigger/建议）
        prompt = _converge_user_prompt(round_no, perceived)
        raw = _orchestrator_chat(
            [{"role": "system", "content": _converge_system_prompt()},
             {"role": "user", "content": prompt}],
            cancel_check=cancel_check,
        )
        data = _parse_json_dict(raw)
        if data is None or not isinstance(data.get("precise"), bool):
            return {"precise": True, "reason": "收敛判定不可用，按需转人工"}
        return {"precise": data["precise"], "reason": data.get("reason") or ""}
    return {"precise": True, "reason": "审核无异常证据，判定完成"}


# ================= WorkflowTool executors（docs/WorkflowTool工作流工具方案.md §6）=================
def _workflow_ctx(args, ctx):
    """workflow 工具统一 ctx：conversation_id 缺省建 lead 会话（Lead 唯一对话出口）。"""
    from ...models import Conversation

    conversation_id = ctx.get("conversation_id")
    if not conversation_id:
        conversation_id = Conversation.objects.create(agent="lead").id
        ctx["conversation_id"] = conversation_id
    return conversation_id


def start_workflow_executor(args, ctx):
    """start_workflow executor：注册表白名单 + input_schema 校验 → journal 登记排队。

    轻量不阻塞（不执行任何子 agent）；返回 {run_id, workflow_id, conversation_id,
    status:"queued"}。前端识别 run_id → 调 /stream 接续执行。
    """
    from apps.agent.workflow import get_workflow, journal
    from apps.agent.workflow.compiler import validate_inputs

    workflow_id = args.get("workflow_id")
    spec = get_workflow(workflow_id) if workflow_id else None
    if spec is None:
        return {"error": f"未知工作流「{workflow_id}」（可选：{list_workflow_ids()}）"}
    inputs = args.get("inputs") or {}
    err = validate_inputs(spec.get("input_schema"), inputs)
    if err:
        return {"error": f"工作流输入校验失败：{err}"}

    conversation_id = _workflow_ctx(args, ctx)
    run_id = journal.new_run_id()
    journal.create_journal(run_id, workflow_id, conversation_id, inputs)
    journal.append_event(run_id, {"event": "started", "workflow_id": workflow_id})
    return {
        "run_id": run_id,
        "workflow_id": workflow_id,
        "conversation_id": conversation_id,
        "status": "queued",
        "message": "工作流已排队，前端将自动接续执行（SSE 进度可查）",
    }


def query_workflow_executor(args, ctx):
    """query_workflow executor：读 journal/execstate 状态摘要（Lead 感知阶段用）。"""
    from apps.agent.util import execstate
    from apps.agent.workflow import journal

    run_id = args.get("run_id")
    state = journal.read_state(run_id)
    if state is None:
        return {"error": f"工作流运行「{run_id}」不存在或已过期"}
    steps = state.get("steps") or []
    done = sum(1 for s in steps if s.get("status") in ("done", "ok", "skipped"))
    cache_hits = sum(1 for s in steps if s.get("cache_hit"))
    # 步骤总数取 workflow 节点数（排队期 journal 尚无步骤记录）
    total = 0
    from apps.agent.workflow import get_workflow

    wf_spec = get_workflow(state.get("workflow_id"))
    if wf_spec is not None:
        total = len(wf_spec.get("nodes") or [])
    ex = None
    if state.get("conversation_id"):
        ex = execstate.get_exec(state["conversation_id"], "lead")
    return {
        "run_id": run_id,
        "workflow_id": state.get("workflow_id"),
        "status": state.get("status"),
        "conversation_id": state.get("conversation_id"),
        "steps_done": done,
        "steps_total": total,
        "cache_hits": cache_hits,
        "pending_confirm": state.get("pending_confirm"),
        "exec_status": (ex or {}).get("status") if ex else None,
        "summary": state.get("summary"),
    }


def resume_workflow_executor(args, ctx):
    """resume_workflow executor：journal 恢复 + inputs 覆写 + 排队登记（缓存判定在 runtime）。"""
    from apps.agent.workflow import journal, states
    from apps.agent.workflow.compiler import validate_inputs
    from apps.agent.workflow.resume import mark_queued

    run_id = args.get("run_id")
    state = journal.read_state(run_id)
    if state is None:
        return {"error": f"工作流运行「{run_id}」不存在或已过期"}
    conversation_id = _workflow_ctx(args, ctx)
    if state.get("conversation_id") and state["conversation_id"] != conversation_id:
        return {"error": "会话不一致，无法恢复该工作流运行"}

    inputs_override = args.get("inputs_override")
    if inputs_override:
        from apps.agent.workflow import get_workflow

        spec = get_workflow(state.get("workflow_id"))
        if spec is None:
            return {"error": f"工作流「{state.get('workflow_id')}」已下线，无法恢复"}
        err = validate_inputs(spec.get("input_schema"), inputs_override)
        if err:
            return {"error": f"工作流输入校验失败：{err}"}
    if not mark_queued(run_id, conversation_id, inputs_override):
        return {"error": "工作流恢复失败（journal 不可写）"}
    journal.append_event(run_id, {"event": "resumed"})
    return {
        "run_id": run_id,
        "workflow_id": state.get("workflow_id"),
        "conversation_id": conversation_id,
        "status": "queued",
        "message": "工作流已恢复排队，未改动的步骤将按缓存复用",
    }


def list_workflow_ids() -> list:
    """已注册流水线 id 列表（错误提示/目录用）。"""
    from apps.agent.workflow import workflow_catalog

    return [w["id"] for w in workflow_catalog()]


__all__ = [
    "build_agents_catalog", "_orchestrator_model", "_orchestrator_chat",
    "generate_plan", "lead_decide", "delegate_to_agent_executor",
    "execute_plan", "_run_parallel_delegation", "generate_unified_reply",
    "param_gate", "run_main_loop", "_resolve_ref_gdf", "_SUB_AGENT_NAMES",
    "_parse_decision_response", "run_lead_gate",
    "start_workflow_executor", "query_workflow_executor", "resume_workflow_executor",
    "list_workflow_ids",
]