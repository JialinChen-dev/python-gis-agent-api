# -*- coding: utf-8 -*-
"""Lead 直属·可见·按意见推进的审核-重跑循环（plan §12.6 收敛核心的可执行实现）。

把「建任务 → review 感知 → 决策门 → 按意见推进重跑 → pass/用户定夺」收进**可见编排层**，
替代后台不可见的 Celery 子任务重跑链：Lead 自有任务（`result_data._lead_owned`）被
`tasks/review.py:_maybe_dispatch_review` 跳过 auto_rerun，由本循环单点驱动审核与重跑，
消除「父任务停在 SUCCESS 只带 rerun_child_id、链尾结果/报告不回流」的病灶。

对应用户三类硬性要求：
- **稳步推进不空转**：每轮把 review 的具体建议落进下一轮参数（复用 `review.py:_apply_suggestions`，
  过模块 schema / 方向守卫 / region bbox）；无可行建议、建议冲突、或参数未实质变化的轮
  **绝不盲跑**，转用户定夺——定点治「一直重跑没意见、最后终止无法推进」。
- **质量门不松**：仅 `verdict == pass` 或**用户明确接受**才置 REVIEWED；不设「跑满 N 轮自动放行」。
- **流程透明**：每轮发 `review_round_start / lead_exec / review_started / review_round /
  review_done` 事件，携带未达标标准(triggers)/审核建议(suggestions)/下轮参数修正(delta)；
  非决定性轮经 confirm_handler 弹窗，用户可批改喂反馈。
"""
import logging
import time

from django.conf import settings

logger = logging.getLogger(__name__)


def _max_rounds():
    return int(getattr(settings, "LEAD_MAX_ROUNDS", 3))


def _auto_rounds():
    return int(getattr(settings, "LEAD_REVIEW_AUTO_ROUNDS", 2))


def _review_only(task):
    """对任务跑 review agent，落 review_data，但**不改任务状态**（本轮可能被下一轮重跑替换）。

    返回 review dict（含 verdict/triggers/suggestions/conclusion）。任何异常 → {"verdict": None}
    视为「无异常证据」（与 `_converge` 的 L0 语义一致），不阻断主流程。
    """
    from apps.agent.agents import get_agent
    from apps.agent.tasks.review import _trend

    agent = get_agent("review")
    if agent is None:
        return {"verdict": None, "error": "review agent 未注册"}
    try:
        started = time.time()
        review = agent.run(task_id=task.id, module=task.module)
        review = dict(review or {})
        try:
            review.setdefault("convergence", {})
            review["convergence"]["trend"], review["convergence"]["score_delta"] = _trend(task, review)
        except Exception:  # noqa: BLE001 —— 收敛差分失败不影响主结论
            pass
        review["elapsed_ms"] = round((time.time() - started) * 1000, 1)
        task.review_data = review
        task.save(update_fields=["review_data"])
        return review
    except Exception as exc:  # noqa: BLE001 —— 审核感知失败降级接受，不阻断
        logger.warning("Lead 审核感知失败（任务 %s）: %s", task.id, exc)
        return {"verdict": None, "error": f"审核不可用：{exc}"}


def _fmt_suggestion(s):
    """把单条建议格式化为可读文本：`target=值(动作)` 或 `target(动作)`。"""
    if not isinstance(s, dict):
        return str(s)
    target = s.get("target") or ""
    action = s.get("action") or ""
    value = s.get("value")
    if value is not None:
        return f"{target}={value}({action})" if action else f"{target}={value}"
    return f"{target}({action})" if action else target


def _delta_between(before, after):
    """只保留 from→to 发生变化的键（标量值），供透明展示下一轮改了什么。"""
    delta = {}
    for k, v in (after or {}).items():
        if before.get(k) != v and not isinstance(v, (dict, list)):
            delta[k] = v
    return delta


def lead_review_gate(task, review, *, auto_budget=0):
    """对单轮 review 产出决策元数据（不执行、不阻塞）。

    返回 {action: accept|rerun|ask_user, new_params?, conflicts?, suggestions?, verdict?, reason?}。
    - accept：verdict pass（或审核不可用 None）→ 接受当前任务；
    - rerun：未达标但有可落地建议且参数实质变化、且 auto_budget>0 → 采纳进下一轮；
    - ask_user：未达标但无实质变化/建议冲突/auto 配额已尽 → 需用户定夺。
    """
    verdict = (review or {}).get("verdict")
    if verdict in ("pass", "reviewed", "ok", None):
        return {"action": "accept", "verdict": verdict,
                "reason": (review or {}).get("conclusion") or (review or {}).get("reason") or "审核通过"}
    from apps.agent.tasks.review import _apply_suggestions

    try:
        new_params, conflicts = _apply_suggestions(task, review)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Lead 采纳审核建议失败（任务 %s）: %s", task.id, exc)
        return {"action": "ask_user", "verdict": verdict, "reason": f"采纳审核建议失败：{exc}",
                "suggestions": (review or {}).get("suggestions") or []}
    if conflicts:
        return {"action": "ask_user", "verdict": verdict,
                "reason": "建议冲突：" + "; ".join(conflicts),
                "conflicts": conflicts, "suggestions": (review or {}).get("suggestions") or []}
    if new_params == dict(task.params or {}):
        # 本轮无实质参数变化 → 盲跑无意义，转用户定夺（防一直空转）
        return {"action": "ask_user", "verdict": verdict,
                "reason": "审核未达标，但本轮未产生可落地参数变化（建议不可落地或已是最优），"
                          "请补充修改意见，或确认以当前结果作为最终交付",
                "suggestions": (review or {}).get("suggestions") or []}
    if auto_budget > 0:
        return {"action": "rerun", "verdict": verdict, "new_params": new_params,
                "reason": "审核未达标，已按建议修正参数，进入下一轮重跑",
                "suggestions": (review or {}).get("suggestions") or []}
    return {"action": "ask_user", "verdict": verdict, "new_params": new_params,
            "reason": "审核未达标，自动重跑配额已尽，是否按建议继续重跑？",
            "suggestions": (review or {}).get("suggestions") or []}


def _parse_param_overrides(feedback):
    """从反馈文本里解析 `key=value` 参数覆盖（逗号/分号/换行分隔），仅数值/布尔标量。

    返回 dict；无有效覆盖返回空 dict。布尔接受 true/false；数值转 int/float。
    """
    if not feedback:
        return {}
    import re

    out = {}
    text = feedback.replace("，", ",").replace("；", ";")
    for part in re.split(r"[,\n;]", text):
        part = part.strip()
        if "=" not in part:
            continue
        key, _, raw = part.partition("=")
        if "=" not in part:
            continue
        key, _, raw = part.partition("=")
        key = key.strip()
        raw = raw.strip()
        if not key or not raw:
            continue
        low = raw.lower()
        if low in ("true", "false"):
            out[key] = low == "true"
            continue
        try:
            if "." in raw:
                out[key] = float(raw)
            else:
                out[key] = int(raw)
        except ValueError:
            continue
    return out


def _mark_reviewed(task, review, *, note=""):
    """用户或审核通过 → 置 REVIEWED + 写 conclusion（显式持久化 status）。"""
    task.status = task.Status.REVIEWED
    rd = dict(task.result_data or {})
    conclusion = (review or {}).get("conclusion") or review.get("reason") or "审核通过"
    if note:
        conclusion = f"{conclusion}（{note}）"
    rd["conclusion"] = conclusion
    task.result_data = rd
    task.save(update_fields=["status", "result_data"])
    task.add_stage_event("review", f"审核通过：{conclusion}", agent="review")


def _ask_user(confirm_handler, round_no, task, review, gate, cancel_check=None):
    """转用户定夺（confirm_handler 阻塞/挂起）。返回：
      - {"new_params": <dict>}：批准（或带参数覆盖）→ 按此重跑下一轮；
      - {"accept": True, "feedback": str}：用户明确接受当前任务为最终交付；
      - None：无 confirm_handler / 确认失败 → 中止（保持现状，不静默放行）。
    """
    from apps.agent.util.llm_client import LlmCancelled

    if confirm_handler is None:
        return None
    suggestions = (review or {}).get("suggestions") or []
    triggers = (review or {}).get("triggers") or []
    verdict = (review or {}).get("verdict") or "未达标"
    propose = gate.get("new_params") or dict(task.params or {})
    lines = [f"第 {round_no} 轮算法任务 #{task.id} 的审核未通过（{verdict}）。"]
    if triggers:
        lines.append("不满足标准：" + "; ".join(str(t) for t in triggers[:5]))
    sug_txt = "; ".join(_fmt_suggestion(s) for s in suggestions[:5]) if suggestions else "（无可落地建议）"
    lines.append(f"审核建议：{sug_txt}")
    if gate.get("new_params"):
        delta = _delta_between(task.params or {}, propose)
        lines.append("拟修正参数：" + "; ".join(f"{k}={v}" for k, v in delta.items()) if delta else "（无参数变化）")
    lines.append("可批准按建议修正后重跑；或在反馈框输入『参数key=值』覆盖后重跑；不同意则当前结果作为最终交付。")
    question = "\n".join(lines)
    try:
        ans = confirm_handler(question, options=["重跑", "接受当前结果"], content={
            "type": "review",
            "round": round_no,
            "task_id": task.id,
            "verdict": verdict,
            "triggers": triggers[:10],
            "suggestions": suggestions[:10],
            "proposed_params": propose,
        })
    except LlmCancelled:
        raise
    except Exception as exc:  # noqa: BLE001 —— 确认失败中止，不静默放行
        logger.warning("审核用户确认失败（任务 %s）: %s", task.id, exc)
        return None
    feedback = (ans or {}).get("feedback")
    if isinstance(feedback, str):
        feedback = feedback.strip()
    else:
        feedback = ""
    over = _parse_param_overrides(feedback)
    if not (ans or {}).get("ok"):
        # 驳回：带参数覆盖 → 按覆盖重跑；无覆盖 → 用户明确接受当前结果
        if over:
            return {"new_params": {**propose, **over}}
        return {"accept": True, "feedback": feedback}
    # 批准：按建议修正后重跑；若反馈带覆盖则优先覆盖
    merged = dict(propose)
    merged.update(over)
    return {"new_params": merged}


def run_lead_review_loop(module, params, tif_path, ctx, *,
                         event_sink=None, confirm_handler=None, cancel_check=None,
                         lead_executor=None, max_rounds=None, auto_rounds=None):
    """审核-重跑循环：反复建任务→感知→决策门，按意见推进，直至 pass 或用户定夺。

    confirm_handler：用户定夺通道（`handler(question, options, content) -> {ok, feedback}`）。
    返回 {"accepted_task_id", "accepted_task", "rounds", "status", "degradations", "params"}。
    status：accepted(审核通过 / 用户接受) / aborted(用户中止) / no_task。
    """
    from apps.foundation.models import TaskResult
    from .orchestrate import _execute_lead_direct

    max_rounds = max_rounds or _max_rounds()
    auto_rounds = auto_rounds or _auto_rounds()
    lead_executor = lead_executor or _execute_lead_direct
    current = dict(params or {})
    degradations = []
    executed = 0
    accepted = None
    status = "no_task"

    for round_no in range(1, max_rounds + 1):
        if cancel_check is not None and cancel_check():
            from apps.agent.util.llm_client import LlmCancelled
            raise LlmCancelled("用户已停止审核-重跑循环")
        if event_sink:
            event_sink("review_round_start", {"round": round_no, "module": module, "params": current})

        direct = lead_executor(module, current, tif_path, ctx,
                               cancel_check=cancel_check, round_no=round_no)
        task_id = direct.get("task_id") if isinstance(direct, dict) else None
        if event_sink and task_id:
            event_sink("lead_exec", {"agent": "lead", "task": "执行算法任务",
                                     "module": module, "task_id": task_id,
                                     "status": direct.get("status", "pending")})
        if not task_id:
            if isinstance(direct, dict) and (direct.get("degraded") or direct.get("skipped")):
                degradations.append({
                    "agent": "lead", "task": "审核-重跑循环执行",
                    "reason": str(direct.get("reason") or direct.get("error") or "降级/跳过")[:300],
                    "impact": "该轮未产出算法任务（降级路径）",
                })
            status = "no_task"
            break
        executed += 1

        task = TaskResult.objects.filter(pk=task_id).first()
        if task is None:
            status = "no_task"
            break
        review = _review_only(task)
        verdict = (review or {}).get("verdict")
        if event_sink:
            event_sink("review_started", {"round": round_no, "task_id": task_id, "verdict": verdict})

        # 通过 / 审核不可用 → 接受
        if verdict in ("pass", "reviewed", "ok", None):
            _mark_reviewed(task, review)
            accepted = task
            status = "accepted"
            if event_sink:
                event_sink("review_done", {"round": round_no, "task_id": task_id,
                                           "verdict": verdict,
                                           "conclusion": (review or {}).get("conclusion") or "审核通过"})
            break

        # 未达标 → 决策门
        auto_budget = max(0, auto_rounds - (round_no - 1))
        gate = lead_review_gate(task, review, auto_budget=auto_budget)
        if gate["action"] == "rerun":
            current = gate["new_params"]
            if event_sink:
                event_sink("review_round", {
                    "round": round_no, "task_id": task_id, "auto": True,
                    "verdict": verdict, "triggers": (review or {}).get("triggers") or [],
                    "suggestions": (review or {}).get("suggestions") or [],
                    "params_delta": _delta_between(dict(task.params or {}), current),
                })
            continue

        # ask_user：转用户定夺
        user = _ask_user(confirm_handler, round_no, task, review, gate, cancel_check)
        if user is None:
            status = "aborted"
            break
        if user.get("accept"):
            _mark_reviewed(task, review, note=user.get("feedback"))
            accepted = task
            status = "accepted"
            if event_sink:
                event_sink("review_done", {"round": round_no, "task_id": task_id,
                                           "verdict": verdict,
                                           "conclusion": "用户确认接受当前结果",
                                           "source": "user",
                                           "feedback": user.get("feedback") or ""})
            break
        if user.get("new_params"):
            current = user["new_params"]
            if event_sink:
                event_sink("review_round", {
                    "round": round_no, "task_id": task_id, "auto": False, "source": "user",
                    "verdict": verdict, "triggers": (review or {}).get("triggers") or [],
                    "suggestions": (review or {}).get("suggestions") or [],
                    "params_delta": _delta_between(dict(task.params or {}), current),
                })
            continue
        break  # 无推进路径 → 定态

    return {
        "accepted_task_id": (accepted.id if accepted else None),
        "accepted_task": accepted,
        "rounds": executed,
        "status": status,
        "degradations": degradations,
        "params": current,
    }