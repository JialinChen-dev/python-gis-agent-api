"""执行引擎（docs/WorkflowTool工作流工具方案.md §5/§6）：链式 + 变量域 + 缓存 + 事件。

`run_workflow(workflow, run_id, conversation_id, inputs, *, ctx, event_sink,
confirm_factory, cancel_check, resume_steps)`：

- 顺序执行节点，节点输出写入 `vars[node_id]`，下游经模板引用
  （`{"ref_agent": node_id}` 整节点 / `{"var": "node.field"}` 点路径）；
- 每步：cancel_check → 条件判定（if）→ 模板解析 → 步骤哈希 → **resume 缓存命中
  判定**（同 id+hash 且结果在 journal → 复用，发 cache_hit 事件）→ 执行
  （agent 委派 / task 建任务）→ 结果落 journal → 写 vars → 发事件；
- 确认点：confirm_factory 注入每步（vlm_vector/planner 的 request_user_confirm 挂起，
  经 SSE agent_confirm_request 上行复用 confirm.py）；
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
from .nodes import REF_AGENT_KEY, VAR_KEY

logger = logging.getLogger(__name__)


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
    - cache_enabled：None 时取 settings.WORKFLOW_CACHE_ENABLED。
    - 事件（event_sink(ev, payload)）：agent_started / agent_finished（含 cache_hit）
      / agent_trace（含 index，供 execstate 游标对位）。
    """
    cache_enabled = (
        getattr(settings, "WORKFLOW_CACHE_ENABLED", True)
        if cache_enabled is None else bool(cache_enabled)
    )
    vars = {
        "inputs": dict(inputs or {}),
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

    nodes = list((workflow or {}).get("nodes") or [])
    for index, node in enumerate(nodes):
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
            continue

        template = _node_template(node)
        resolved = resolve_refs(template, vars)
        step_hash = journal.step_hash(_node_spec(node), resolved)

        cache_hit = False
        prior_step = prior.get(node_id)
        if (
            cache_enabled
            and prior_step
            and prior_step.get("hash") == step_hash
            and prior_step.get("status") in ("done", "ok", states.DONE)
            and journal.result_exists(run_id, node_id)
        ):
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
            journal.save_result(run_id, node_id, result)
            journal.update_step(run_id, node_id, status="done", hash=step_hash, cache_hit=False)

        if cache_hit:
            journal.update_step(run_id, node_id, status="done", hash=step_hash, cache_hit=True)

        vars[node_id] = result
        degraded = bool(
            isinstance(result, dict) and (result.get("degraded") or result.get("skipped"))
        )
        if degraded:
            degradations.append({
                "node": node_id,
                "reason": str(
                    (result or {}).get("reason") or (result or {}).get("error")
                    or "步骤降级/跳过"
                )[:300],
                "impact": "该步骤结果不可作为最终依据（降级路径）",
            })

        summary = _node_summary(node, result)
        entry = {
            "index": index, "node": node_id, "agent": label,
            "status": "degraded" if degraded else "ok",
            "summary": summary, "cache_hit": cache_hit,
        }
        trace.append(entry)
        if event_sink:
            event_sink("agent_finished", {
                "agent": label, "task": node_id,
                "ok": not degraded, "summary": summary,
                "index": index, "cache_hit": cache_hit,
            })
            event_sink("agent_trace", dict(entry))

    return {"agent_trace": trace, "degradations": degradations, "vars": vars}


# ---------------- 节点执行 ----------------
def _execute_node(node, resolved, ctx, conversation_id, *, cancel_check, confirm_factory):
    if getattr(node, "type", None) == "task" or (isinstance(node, dict) and node.get("type") == "task"):
        return _run_task_node(node, resolved, ctx, conversation_id)
    return _run_agent_node(node, resolved, ctx, conversation_id,
                           cancel_check=cancel_check, confirm_factory=confirm_factory)


def _run_agent_node(node, resolved, ctx, conversation_id, *, cancel_check, confirm_factory):
    """agent 节点：委派子智能体（llm_param 单轮提取 / 其余走 delegate executor）。"""
    agent_name = _node_attr(node, "agent", "")
    step_ctx = {
        "conversation_id": conversation_id,
        "tif_path": (ctx or {}).get("tif_path"),
        "module": (resolved or {}).get("module") or (ctx or {}).get("module"),
        "params": (resolved or {}).get("params") or (ctx or {}).get("params"),
        "agent_trace": [],
    }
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


def _run_task_node(node, resolved, ctx, conversation_id):
    """task 节点：LLM 参数 + planner 规划值合并（规划优先）→ create_task_and_enqueue。

    resolved 来自 params 模板解析：{module, params, plan_params, refine_vector, ...}。
    """
    from apps.foundation.tasks.task_factory import create_task_and_enqueue

    module = (resolved or {}).get("module") or _node_attr(node, "module")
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
    if refine_vector:
        merged["refine_vector"] = refine_vector

    tif_path = (ctx or {}).get("tif_path")
    input_files = [tif_path] if tif_path else []
    try:
        task_id = create_task_and_enqueue(module, merged, input_files=input_files)
    except Exception as exc:  # noqa: BLE001 —— 建任务失败熔断该步
        logger.warning("workflow task 建任务失败: %s", exc)
        return {"skipped": True, "degraded": True, "error": f"创建算法任务失败：{exc}"}
    return {
        "task_id": task_id, "status": "pending", "module": module,
        "params": merged, "dropped_plan_params": dropped,
    }


# ---------------- 节点辅助 ----------------
def _node_attr(node, key, default=None):
    return getattr(node, key, None) if not isinstance(node, dict) else node.get(key, default)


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
    """节点模板：agent 用 inputs、task 用 params。"""
    if isinstance(node, dict):
        return dict(node.get("inputs") or node.get("params") or {})
    return dict(getattr(node, "inputs", None) or getattr(node, "params", None) or {})


def _node_label(node) -> str:
    """事件/进度条展示标签：agent 名或 task 模块名。"""
    return _node_attr(node, "agent", "") or _node_attr(node, "module", "") or "workflow"


def _node_summary(node, result) -> str:
    """一句话步骤摘要（供 SSE agent_finished 与统一汇报）。"""
    if not isinstance(result, dict):
        return str(result)[:200]
    if result.get("task_id"):
        return f"已创建任务 #{result['task_id']}"
    if result.get("degraded") or result.get("skipped"):
        return str(result.get("reason") or result.get("error") or "降级/跳过")[:200]
    if result.get("refined_polygons") is not None:
        try:
            fc = json.loads(result["refined_polygons"]) if isinstance(result["refined_polygons"], str) else result["refined_polygons"]
            return f"精修完成（{len(fc.get('features', [])) if isinstance(fc, dict) else '?'} 面）"
        except (json.JSONDecodeError, TypeError):
            return "精修完成"
    if result.get("plan_params"):
        keys = ", ".join(str(k) for k in result["plan_params"])[:120]
        return f"规划完成（{keys}）"
    if result.get("params") is not None:
        return "参数提取完成"
    return result.get("summary", "完成")


__all__ = [
    "resolve_refs", "eval_condition", "run_workflow",
    "_execute_node", "_run_agent_node", "_run_task_node",
]
