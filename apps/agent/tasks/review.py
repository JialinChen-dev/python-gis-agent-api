# -*- coding: utf-8 -*-
"""审核-反思-重跑闭环：Lead 主决策 + 同任务重入队（plan §10.2/§10.6/§10.7，P4/P5/P6/P8，审核模式切换 v2）。

- **信号钩子**（`register_signals`，由 AppConfig.ready() 调用）：TaskResult 迁移到
  SUCCESS 时自动入队 `run_task_review`（`REVIEW_ENABLED` + `REVIEW_TASK_HOOK` 守卫，
  终态 REVIEWED/REJECTED/PENDING_REVIEW 不再审）；同任务重入队后再次 SUCCESS 同样触发（round+1）；
- **run_task_review**：调 review agent（get_agent("review").run）→ 落 `review_data`
  （含 round/triggers/suggestions/convergence）→ 按 verdict 决策：
  - pass → REVIEWED + `result_data.conclusion`（UX4）；
  - fail → **Lead 主决策**（Lead 是关键评定专家，只读文本审核摘要）：
    - Lead 裁决 rerun 且给出可落地 params_delta → **同任务重新入队**
      （`_re_enqueue_task`：更新 params、status→PENDING、refine_rounds+1、沿用原图，
      不新建子任务、无 parent 链）；params_delta 过模块 schema（P6）、bbox 键须与
      TIF 范围相交（防占位符毒参）；
    - Lead 裁决 accept（v4 §10.7 宏观一致性四维度达标，判定唯一依据 = VLM 宏观复核）→
      **直接 REVIEWED** + `result_data.optimization_note`（报告带出"遗留与换图建议"，用户按报告调整影像）；
    - 无落地参数 / 达上限 / 收敛判停 / R01 产物缺失（系统级） → PENDING_REVIEW
      （**告知用户由用户定夺**：前端弹窗二选一「按建议重跑/接受当前结果」，绝不卡停降级循环）。
- **审计**：每次采纳/重跑写父任务 stage_log（stage="review"，扩展键 agent/latency_ms）。

红线（§10.7）：任何异常 → 降级（不改判/转用户），绝不向上抛；LlmCancelled 不适用本链路
（后台任务链无用户连接，取消经 REVIEW_ENABLED 总开关 + 人工复核 API）。
"""
import logging
import time

from celery import shared_task
from django.conf import settings
from django.db.models.signals import post_save, pre_save

from apps.agent.agents import get_agent
from apps.agent.tools.review_tools import _first_tif
from apps.foundation.models import TaskResult

logger = logging.getLogger(__name__)


# ---------------- 配置 ----------------
def _max_rounds():
    return int(getattr(settings, "REVIEW_MAX_ROUNDS", 3))


def _auto_rounds():
    return int(getattr(settings, "REVIEW_AUTO_ROUNDS", 2))


def _convergence_window():
    return int(getattr(settings, "REVIEW_CONVERGENCE_WINDOW", 2))


# ---------------- 主流程 ----------------
def review_task(task_id, *, auto_rerun=True):
    """审核单个任务并落 review_data；按 verdict 决策状态迁移与（可选）自动重跑。

    auto_rerun=False（手动重审端点）：失败一律置 PENDING_REVIEW（不自动重跑），
    由用户在人工复核弹窗决定。返回 (task, review)。
    """
    task = TaskResult.objects.get(id=task_id)
    if task.status in TaskResult.REVIEW_TERMINAL_STATUSES:
        return task, (task.review_data or {})

    agent = get_agent("review")
    if agent is None:
        _mark_human(task, "review agent 未注册，转人工")
        return task, (task.review_data or {})

    started = time.time()
    review = agent.run(task_id=task.id, module=task.module)
    review["convergence"]["trend"], review["convergence"]["score_delta"] = _trend(task, review)
    _persist_review(task, review, elapsed=time.time() - started)

    if review.get("verdict") == "pass":
        task.status = TaskResult.Status.REVIEWED
        if review.get("conclusion"):
            rd = dict(task.result_data or {})
            rd["conclusion"] = review["conclusion"]
            task.result_data = rd
        # 显式持久化状态（add_stage_event 的 update_fields 不含 status）
        task.save(update_fields=["status", "result_data"])
        task.add_stage_event("review", "审核通过", agent="review",
                             latency_ms=round((time.time() - started) * 1000, 1))
        return task, review

    # ---- v4 §10.7：R01 产物文件缺失 = 系统级异常（连产物文件都没有，无可交付可言）→
    # ---- 直接转人工，不调 Lead LLM 决策（唯一保留的"硬底线"，非影像语义）；
    # ---- 空面（R02）并入「主体遗漏」维度：VLM 宏观复核通过且无 target_missing/topology_break
    # ---- 指控 → 合理空（主体无遗漏，通过）；异常空（大块漏画/拓扑断裂）→ not_meet。
    if any(isinstance(t, dict) and t.get("rule_id") == "R01" for t in (review.get("triggers") or [])):
        _mark_human(task, "产物文件缺失（R01，系统级异常），转人工复核")
        return task, review

    # ---- v4 §10.7 Q12-A：VLM 判定依据缺失（pending_review：视觉复核不可用/降级/无法严谨归因）
    # ---- → **直接转人工**，不调 Lead LLM 决策（Lead 同样没有依据可严谨裁决，避免空转/拍脑袋）。
    if review.get("verdict") == "pending_review":
        basis = ((review.get("visual") or {}).get("reason")) or "VLM 视觉复核不可用/降级，宏观判定依据缺失"
        _mark_human(task, f"视觉复核依据缺失（{basis}），交由用户定夺")
        return task, review

    # ---- 不达标：Lead 决策（Lead 是主要决策人/关键评定专家）----
    r = task.refine_rounds
    if not auto_rerun:
        # 手动重审端点：不自动重跑，转用户定夺（PENDING_REVIEW 弹窗）
        _mark_human(task, f"审核未通过（{review.get('verdict')}）：{review.get('reason') or ''}")
        return task, review

    stop = _convergence_stop(task, review)
    if stop:
        _mark_human(task, f"收敛判停（{stop}），交由用户定夺")
        return task, review
    if r >= _max_rounds():
        _mark_human(task, f"已达重跑上限（{_max_rounds()} 轮），交由用户定夺")
        return task, review
    if r >= _auto_rounds():
        _mark_human(task, f"第 {r + 1} 轮重跑需用户确认（前 {_auto_rounds()} 轮已自动执行）")
        return task, review

    decision = _lead_rerun_decision(task, review, round_no=r + 1)
    if decision.get("action") != "rerun":
        # v4 §10.7：Lead 按宏观一致性四维度裁决「接受」（判定唯一依据 = VLM 宏观复核；
        # 严禁对边缘几像素/小角不尖/1-2 米偏移吹毛求疵）→ **直接 REVIEWED**
        # （不再转人工弹窗；唯二转人工保留：R01 产物缺失 / 无落地参数 /
        # 达上限 / 收敛判停 / 手动端点 / pending_review 判定依据缺失）。分级/遗留/优化写入
        # result_data —— 报告节点自动带出「遗留与换图建议」，用户此后按报告调整影像即可
        # （重跑治不了影像问题，不再空转）。
        note = (
            f"Lead 裁决接受（grade={decision.get('grade')}，"
            f"meets_minimum={decision.get('meets_minimum')}）：{decision.get('reason') or ''}"
        )
        opt = (decision.get("optimization") or "").strip()
        if opt:
            note += f"；遗留：{opt}"
        _mark_reviewed(task, review, note=note, optimization=opt)
        return task, review

    new_params, dropped = _apply_lead_delta(task, decision)
    if not new_params or new_params == dict(task.params or {}):
        _mark_human(task, f"Lead 建议重跑但无落地参数变化（{'; '.join(dropped) or '全部门控'}），交由用户定夺")
        return task, review

    ret = _re_enqueue_task(task, new_params)
    if ret is None:
        _mark_human(task, "同任务重新入队失败（原图缺失/入队异常），交由用户定夺")
        return task, review
    task.add_stage_event(
        "review",
        f"Lead 决策重跑 #{r + 1} 轮：{decision.get('optimization') or '按建议修正参数'}"
        + (f"（grade={decision.get('grade') or ''}，{decision.get('reason') or ''}）"
           if decision.get('reason') else ""),
        agent="review",
        latency_ms=round((time.time() - started) * 1000, 1),
    )
    return task, review


def _persist_review(task, review, *, elapsed=None):
    """落 review_data（含收敛趋势）；review_data 只存文本证据，不存渲染图（现渲染原则）。"""
    data = dict(review or {})
    if elapsed is not None:
        data["elapsed_ms"] = round(elapsed * 1000, 1)
    task.review_data = data
    task.save(update_fields=["review_data"])


def _mark_human(task, reason):
    """置 PENDING_REVIEW（转人工终审/用户定夺，§10.7）。显式持久化状态。"""
    task.status = TaskResult.Status.PENDING_REVIEW
    task.review_data = dict(task.review_data or {})
    task.review_data["pending_review_reason"] = reason
    task.save(update_fields=["status", "review_data"])
    task.add_stage_event("review", reason, agent="review")
    return task


def _mark_reviewed(task, review, *, note="", optimization=""):
    """v4 §10.7：Lead 按宏观一致性四维度裁决「接受」→ **直接 REVIEWED**。

    - 不再转人工弹窗（用户确认：达到最低限度即通过，遗留/优化写进流程结果报告）；
    - 结论与遗留优化（`result_data.conclusion` / `result_data.optimization_note`）
      由报告节点自动带出；R01 产物缺失仍走 `_mark_human`（唯一系统级兜底）。
    """
    task.status = TaskResult.Status.REVIEWED
    rd = dict(task.result_data or {})
    conclusion = (review or {}).get("conclusion") or (review or {}).get("reason") or "审核通过"
    if note:
        conclusion = f"{conclusion}（{note}）"
    rd["conclusion"] = conclusion
    if optimization:
        rd["optimization_note"] = optimization
    else:
        rd.pop("optimization_note", None)
    task.result_data = rd
    # v4 Q9-A：Lead/用户「接受」= 最终判定通过 → 覆盖 review_data.verdict=pass，
    # 前端结果节点标签从「未达标(not_meet)」翻转为「通过」——接受即终态放行，不再残留打回字样。
    rvd = dict(task.review_data or {})
    rvd["verdict"] = "pass"
    task.review_data = rvd
    task.save(update_fields=["status", "result_data", "review_data"])
    task.add_stage_event(
        "review", f"Lead 裁决接受当前结果（宏观一致性达标）", agent="review",
    )
    return task


# ---------------- Lead 决策（非 workflow 信号链共用；Lead 是主要决策人/关键评定专家） ----------------
def _lead_rerun_decision(task, review, *, round_no):
    """Lead 审核-重跑决策（转发 agents.lead.orchestrate.lead_rerun_decision）。

    返回 {action: "rerun"|"accept", grade, meets_minimum, reason, optimization,
          params_delta, conclusion}；任何失败由 orchestrate 降级 accept（绝不抛）。
    """
    from apps.agent.agents.lead.orchestrate import lead_rerun_decision

    return lead_rerun_decision(task, review, round_no=round_no)


def _bbox_intersects_tif(task, bbox):
    """bbox 与任务输入 TIF 地理范围相交校验（防占位符毒参的最后防线）。

    任一环节异常 → False（该建议丢弃）。TIF 缺省（无影像）→ False（不允许凭空 bbox）。
    """
    tif = _first_tif(task.input_files)
    if not tif:
        return False
    try:
        from apps.foundation.geo.raster import tif_bounds_4326

        tx0, ty0, tx1, ty1 = tif_bounds_4326(tif)
        x0, y0, x1, y1 = (float(v) for v in bbox)
    except Exception:  # noqa: BLE001 —— 读不到范围/格式非法按不相交处理
        return False
    return not (x1 < tx0 or x0 > tx1 or y1 < ty0 or y0 > ty1)


def _apply_lead_delta(task, decision):
    """落地 Lead 的 params_delta（P6 门控）：只采纳过模块 schema 的字段。

    - bbox 键：**必须**与任务输入 TIF 范围相交（`_bbox_intersects_tif`），否则丢弃
      ——Lead 看不到影像地理范围，凡给出的 bbox 一律按「需与 TIF 相交」校验，
      不交即毒参（占位符 [0.1,0.2,0.3,0.4] 在此被拒，根因修复）；
    - 其余字段过 `_schema_ok`；未过 → 丢弃并在 dropped 记录（供审计/弹窗展示）。
    返回 ({落地后 params} | None, dropped 列表)。无delta/全丢弃 → None。
    """
    delta = (decision or {}).get("params_delta") or {}
    if not isinstance(delta, dict) or not delta:
        return None, ["Lead 未产出 params_delta"]
    schema = _module_schema(task.module)
    params = dict(task.params or {})
    dropped = []
    for k, v in delta.items():
        if k == "bbox":
            if _bbox_intersects_tif(task, v):
                params["bbox"] = [float(x) for x in v]
            else:
                dropped.append("bbox(不与影像范围相交)")
            continue
        if _schema_ok(schema, k, v):
            params[k] = v
        else:
            dropped.append(f"{k}(schema 校验未过)")
    return params, dropped


def _re_enqueue_task(task, new_params):
    """同任务重新入队（删子任务重跑：不建 TaskResult、无 parent 链）。

    复用 foundation.task_factory.re_enqueue_task（更新 params、status→PENDING、
    refine_rounds+1、沿用原图、重新入队算法任务），成功后补落
    `review_data.rerun_same_task=True`（任务 id 不变，供 report 门控/人工复核
    端点识别「同任务重跑进行中」，与 views.py human_rerun 路径语义一致）。
    失败返回 None（转用户）。
    """
    from apps.foundation.tasks.task_factory import re_enqueue_task

    try:
        ret = re_enqueue_task(task, params=new_params)
    except Exception:  # noqa: BLE001 —— 兜底：失败转用户，绝不抛
        logger.exception("同任务重入队异常（task %s）", task.id)
        return None
    if ret is None:
        return None
    try:
        rd = dict(ret.review_data or {})
        rd["rerun_same_task"] = True
        ret.review_data = rd
        ret.save(update_fields=["review_data"])
    except Exception:  # noqa: BLE001 —— 标记失败不影响重跑本身
        logger.warning("同任务重入队标记落库失败（task %s）", task.id)
    return ret


# ---------------- 收敛（P4 加权判定） ----------------
def _trend(task, review):
    """本轮与父轮（task.parent_task_id.review_data）的加权评分差分 + 三态趋势。

    返回 (trend, score_delta)；无父轮 → (None, None)。
    """
    parent = task.parent_task_id
    if parent is None:
        return None, None
    pdata = parent.review_data or {}
    pscore = (pdata.get("convergence") or {}).get("score")
    cscore = (review.get("convergence") or {}).get("score")
    if pscore is None or cscore is None:
        return None, None
    delta = round(float(cscore) - float(pscore), 3)
    trend = "improving" if delta < 0 else ("worsening" if delta > 0 else "no_change")
    return trend, delta


def _convergence_stop(task, review):
    """收敛判停（§10.7/P4）：沿父链回溯 REVIEW_CONVERGENCE_WINDOW 轮，
    连续无改善（score_delta >= 0）→ 停；相对父轮新增 hard trigger（恶化）→ 立即停。

    首轮（无父任务）不判恶化——首次出现的硬错误是正常审核发现，非「恶化」。
    """
    # 恶化：相对父轮出现新增 hard trigger（仅当存在父轮）
    parent = task.parent_task_id
    if parent is not None:
        prev_hard = {
            t.get("rule_id") for t in (parent.review_data or {}).get("triggers") or []
            if t.get("severity") == "hard"
        }
        cur_hard = {
            t.get("rule_id") for t in (review.get("triggers") or [])
            if t.get("severity") == "hard"
        }
        if cur_hard - prev_hard:
            return f"新增硬错误（{sorted(cur_hard - prev_hard)}）"

    window = _convergence_window()
    streak, node = 0, task
    cur = review
    for _ in range(window):
        if node is None or node.parent_task_id is None:
            break
        pdata = node.parent_task_id.review_data or {}
        pscore = (pdata.get("convergence") or {}).get("score")
        cscore = (cur.get("convergence") or {}).get("score")
        if pscore is None or cscore is None:
            break
        if float(cscore) >= float(pscore):
            streak += 1
        else:
            break  # 有改善即中断
        cur = pdata
        node = node.parent_task_id
    if streak >= window:
        return f"连续 {window} 轮无改善（加权 trigger 评分未下降）"
    return None


# ---------------- 建议采纳（P5/P6） ----------------
def _module_schema(module):
    """模块 JSON Schema（P6 共享约束源：与 llm_param 参数提取同源）。失败返回 None。"""
    try:
        from apps.agent.agents.llm_param.schemas import module_schema

        return module_schema(module)
    except Exception:  # noqa: BLE001
        return None


def _schema_ok(schema, field, value):
    """按模块 schema 校验单个建议值（P6）；非法返回 False（建议丢弃）。"""
    if schema is None:
        return False
    prop = (schema.get("properties") or {}).get(field)
    if not prop:
        return False
    ptype = prop.get("type")
    if ptype == "integer":
        if isinstance(value, bool):
            return False
        if isinstance(value, float):
            if not value.is_integer():
                return False
            value = int(value)
        elif not isinstance(value, int):
            return False
    elif ptype == "number":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return False
    elif ptype == "string":
        if not isinstance(value, str):
            return False
        if prop.get("enum") and value not in prop["enum"]:
            return False
    elif ptype == "boolean":
        # 只接受真 bool（排除整数 0/1 伪装，bool 是 int 子类需显式排除）
        if not isinstance(value, bool):
            return False
    else:
        return False
    if prop.get("minimum") is not None and value < prop["minimum"]:
        return False
    if prop.get("maximum") is not None and value > prop["maximum"]:
        return False
    return True


def human_rerun(task, corrected_params):
    """人工复核「修正值重跑」（§10.9/P6，新语义：**同任务重新入队，不建子任务**）。

    修正参数过模块 JSON Schema 校验 → 复用 `_re_enqueue_task` 更新同一任务的
    params/status（PENDING）/rounds 并重新入队（原图沿用，无 parent 链）。
    返回 (task, errors)：task=None 时 errors 为失败原因（前端提示，不抛）。
    """
    schema = _module_schema(task.module)
    params = dict(task.params or {})
    dropped = []
    for key, value in (corrected_params or {}).items():
        if _schema_ok(schema, key, value):
            params[key] = value
        else:
            dropped.append(key)
    if dropped:
        return None, f"修正参数未通过模块 schema 校验，已忽略：{', '.join(dropped)}"
    ret = _re_enqueue_task(task, params)
    if ret is None:
        return None, "原图缺失或任务重新入队失败，无法重跑"
    return ret, None


# ---------------- Celery 任务 ----------------
def run_task_review_impl(task_id, *, auto_rerun=True):
    """审核入口实现（供 Celery 任务与手动重审端点复用）；任何异常降级转人工，绝不抛。"""
    try:
        return review_task(task_id, auto_rerun=auto_rerun)
    except TaskResult.DoesNotExist:
        logger.warning("审核任务 %s 不存在（忽略）", task_id)
        return None, None
    except Exception as exc:  # noqa: BLE001 —— 熔断：审核异常转人工，主链路不中断
        logger.exception("审核闭环异常（task %s）", task_id)
        try:
            task = TaskResult.objects.get(id=task_id)
            _mark_human(task, f"审核闭环异常：{exc}")
            return task, (task.review_data or {})
        except TaskResult.DoesNotExist:
            return None, None


@shared_task(name="apps.agent.tasks.review.run_task_review", max_retries=2)
def run_task_review(task_id):
    """Celery 任务入口（自动重跑=开）。"""
    run_task_review_impl(task_id, auto_rerun=True)


# ---------------- 信号钩子 ----------------
def _stash_prev_status(sender, instance, **kwargs):
    """pre_save：记录旧 status（post_save 检测是否刚迁移到 SUCCESS）。"""
    instance._prev_status = None  # noqa: SLF001
    if instance.pk and not instance._state.adding:
        try:
            instance._prev_status = TaskResult.objects.filter(pk=instance.pk) \
                .values_list("status", flat=True).first()  # noqa: SLF001
        except Exception:  # noqa: BLE001 —— 读取失败按无旧值处理（防御）
            instance._prev_status = None  # noqa: SLF001


def _maybe_dispatch_review(sender, instance, **kwargs):
    """post_save：任务刚迁移到 SUCCESS → 入队审核（自动重跑链由子任务 SUCCESS 续接）。"""
    try:
        if not getattr(settings, "REVIEW_ENABLED", True):
            return
        if not getattr(settings, "REVIEW_TASK_HOOK", True):
            return
        if (instance.result_data or {}).get("_workflow_run_id"):
            return  # WorkflowTool 流水线内任务：由 review 节点同步负责，免信号链双跑
        if (instance.result_data or {}).get("_lead_owned"):
            return  # Lead 编排自有任务：由可见的 lead_review_loop 单点审核，免信号链双跑
        prev = getattr(instance, "_prev_status", None)
        if prev == TaskResult.Status.SUCCESS:
            return  # 状态未迁移到 SUCCESS（审核/复核自身的保存）
        if instance.status != TaskResult.Status.SUCCESS:
            return
        if instance.refine_rounds and instance.refine_rounds > _max_rounds():
            return
        dispatch_review(instance.id)
    except Exception as exc:  # noqa: BLE001 —— 信号异常绝不影响主链路
        logger.warning("审核信号分发失败（忽略）: %s", exc)


def dispatch_review(task_id):
    """入队审核任务（独立函数便于测试打桩）；Redis/Celery 不可用降级同步执行。"""
    try:
        run_task_review.delay(task_id)
    except Exception as exc:  # noqa: BLE001
        logger.warning("审核任务入队失败（降级同步执行）: %s", exc)
        run_task_review_impl(task_id, auto_rerun=True)


def register_signals():
    """注册审核信号（AppConfig.ready() 调用；重复注册由 Django 去重）。"""
    pre_save.connect(_stash_prev_status, sender=TaskResult, weak=False)
    post_save.connect(_maybe_dispatch_review, sender=TaskResult, weak=False)
