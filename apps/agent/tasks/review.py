# -*- coding: utf-8 -*-
"""审核-反思-重跑闭环：Celery 任务链 + 信号钩子（plan §10.2/§10.6/§10.7，P4/P5/P6/P8）。

- **信号钩子**（`register_signals`，由 AppConfig.ready() 调用）：TaskResult 迁移到
  SUCCESS 时自动入队 `run_task_review`（`REVIEW_ENABLED` + `REVIEW_TASK_HOOK` 守卫，
  终态 REVIEWED/REJECTED/PENDING_REVIEW 不再审）；重跑子任务 SUCCESS 同样触发（round+1）；
- **run_task_review**：调 review agent（get_agent("review").run）→ 落 `review_data`
  （含 round/triggers/suggestions/convergence）→ 按 verdict 决策：
  - pass → REVIEWED + `result_data.conclusion`（UX4）；
  - fail → 达上限 / 需人工确认 / 收敛判停 / 建议冲突 → PENDING_REVIEW（转人工终审）；
          否则自动重跑：建议过模块 JSON Schema 校验（P6）+ 防抖动方向守卫 + region bbox
          覆盖（P5 子图重跑）→ create_task_and_enqueue 子任务（refine_rounds+1、
          parent_task_id 链接、立即复制原图进子任务 uploads 防 cleanup 删图）。
- **审计**：每次采纳/重跑写父任务 stage_log（stage="review"，扩展键 agent/latency_ms）。

红线（§10.7）：任何异常 → 降级（不改判/转人工），绝不向上抛；LlmCancelled 不适用本链路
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

    # ---- 不达标：决策 自动重跑 / 转人工 ----
    if not auto_rerun:
        _mark_human(task, f"审核未通过（{review.get('verdict')}）：{review.get('reason') or ''}")
        return task, review

    stop = _convergence_stop(task, review)
    if stop:
        _mark_human(task, f"收敛判停（{stop}），转人工终审")
        return task, review

    new_params, conflicts = _apply_suggestions(task, review)
    if conflicts:
        _mark_human(task, f"建议冲突转人工：{'; '.join(conflicts)}")
        return task, review

    r = task.refine_rounds
    if r >= _max_rounds():
        _mark_human(task, f"已达重跑上限（{_max_rounds()} 轮），转人工终审")
        return task, review
    if r >= _auto_rounds():
        _mark_human(task, f"第 {r + 1} 轮重跑需人工确认（前 {_auto_rounds()} 轮已静默自动）")
        return task, review

    child = _create_rerun(task, new_params, review)
    if child is None:
        _mark_human(task, "原图缺失，无法自动重跑，转人工")
        return task, review
    # 前端跟随重跑链：子任务 id 写入父 review_data（父任务保持 SUCCESS，最终结果看链尾）
    task.review_data = dict(task.review_data or {})
    task.review_data["rerun_child_id"] = child.id
    task.save(update_fields=["review_data"])
    task.add_stage_event(
        "review", f"审核未通过，已发起第 {r + 1} 轮重跑（子任务 #{child.id}）",
        agent="review", latency_ms=round((time.time() - started) * 1000, 1),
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
    """置 PENDING_REVIEW（转人工终审，§10.7）。显式持久化状态。"""
    task.status = TaskResult.Status.PENDING_REVIEW
    task.review_data = dict(task.review_data or {})
    task.review_data["pending_review_reason"] = reason
    task.save(update_fields=["status", "review_data"])
    task.add_stage_event("review", reason, agent="review")
    return task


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
    else:
        return False
    if prop.get("minimum") is not None and value < prop["minimum"]:
        return False
    if prop.get("maximum") is not None and value > prop["maximum"]:
        return False
    return True


def _valid_bbox(raw):
    """region bbox 合法性（P5）：四角经纬度，min < max，范围粗校验。"""
    if not isinstance(raw, (list, tuple)) or len(raw) != 4:
        return False
    try:
        x0, y0, x1, y1 = (float(v) for v in raw)
    except (TypeError, ValueError):
        return False
    return (-180 <= x0 < x1 <= 180) and (-90 <= y0 < y1 <= 90)


def _parent_suggestions(task):
    parent = task.parent_task_id
    if parent is None:
        return []
    return (parent.review_data or {}).get("suggestions") or []


def _serializer_default(module, field):
    """读取 serializer 字段默认值（P6 同源：与参数提取同一套字段定义）。"""
    try:
        from apps.agent.agents.llm_param.schemas import get_module_serializer_class

        f = get_module_serializer_class(module)().fields.get(field)
        if f is not None and getattr(f, "default", None) is not None:
            return f.default
    except Exception:  # noqa: BLE001
        pass
    return None


def _resolve_suggestion_value(module, field, action, value, params):
    """建议值解析：显式 value → 用；阈值类无值 → 按当前参数或 serializer 默认值乘系数。"""
    if value is not None:
        return value
    if action not in ("decrease_threshold", "increase_threshold"):
        return None
    cur = params.get(field)
    if cur is None or isinstance(cur, bool):
        cur = _serializer_default(module, field)
    if cur is None or isinstance(cur, bool) or not isinstance(cur, (int, float)):
        return None
    try:
        factor = 0.6 if action == "decrease_threshold" else 1.5
        return int(float(cur) * factor)
    except (TypeError, ValueError):
        return None


def _apply_suggestions(task, review):
    """采纳建议（§10.6）：过模块 schema 校验（P6）+ 防抖动方向守卫 + region bbox 覆盖（P5）。

    返回 (new_params, conflicts)。conflicts 非空 → 转人工（不自动重跑）。
    """
    module = task.module
    schema = _module_schema(module)
    prev = {(s.get("target"), s.get("action")): s for s in _parent_suggestions(task) if isinstance(s, dict)}
    params = dict(task.params or {})
    conflicts, adopted = [], []

    for s in (review.get("suggestions") or []):
        if not isinstance(s, dict) or not s.get("action"):
            continue
        target = s.get("target") or ""
        action = s.get("action") or ""
        if target == "region":
            bbox = s.get("bbox")
            if _valid_bbox(bbox):
                params["bbox"] = [float(v) for v in bbox]
                adopted.append(f"region={bbox}")
            continue
        if not target.startswith("params."):
            continue
        field = target[len("params."):]
        value = _resolve_suggestion_value(module, field, action, s.get("value"), params)
        if not _schema_ok(schema, field, value):
            # 阈值建议无法落地（无值可推/非法）→ 若标记 fallback_region 则退化为全图重检
            if s.get("fallback_region"):
                adopted.append(f"{field} 建议不可落地，回退区域重检")
                continue
            continue  # 非法建议丢弃（不阻断）
        # 防抖动（§10.6）：同一 target 父轮有建议 → 同向采纳 / 反向（一升一降）冲突转人工
        prev_s = next((ps for (tg, _a), ps in prev.items() if tg == target), None)
        if prev_s is not None and prev_s.get("action") != action:
            conflicts.append(f"{field}: {prev_s.get('action')} → {action}")
            continue
        params[field] = value
        adopted.append(f"{field}={value}({action})")

    if conflicts:
        return params, conflicts
    if not adopted:
        return params, ["无可用建议（全部被 schema 校验剔除）"]
    return params, []


def _create_rerun(parent, new_params, review):
    """创建重跑子任务（§10.6）：原图立即复制进子任务 uploads（防 cleanup 删图），
    refine_rounds+1、parent 链接。失败返回 None（转人工）。"""
    from apps.foundation.tasks.task_factory import create_task_and_enqueue

    tif = _first_tif(parent.input_files)
    if not tif:
        return None
    try:
        child_id = create_task_and_enqueue(
            module_name=parent.module,
            params=new_params,
            input_files=[tif],
            file_refs=None,
        )
        child = TaskResult.objects.get(id=child_id)
        child.refine_rounds = parent.refine_rounds + 1
        child.parent_task_id = parent
        child.save(update_fields=["refine_rounds", "parent_task_id"])
        return child
    except Exception as exc:  # noqa: BLE001 —— 建任务失败不阻断（转人工）
        logger.exception("审核重跑建任务失败")
        return None


def human_rerun(task, corrected_params):
    """人工复核「修正值重跑」（§10.9/P6）：修正参数过模块 JSON Schema 校验 → 创建子任务。

    返回 (child, errors)：child=None 时 errors 为失败原因（前端提示，不抛）。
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
    child = _create_rerun(task, params, {})
    if child is None:
        return None, "原图缺失或建任务失败，无法重跑"
    return child, None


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
