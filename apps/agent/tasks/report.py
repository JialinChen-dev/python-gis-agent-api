# -*- coding: utf-8 -*-
"""报告生成：Celery 任务 + 信号钩子（plan §13.5，仿 `tasks/review.py` 模式）。

- **信号钩子**（`register_signals`，由 AppConfig.ready() 调用）：任务迁移到**终态可交付态**
  （`REVIEWED`，或 review 不启用时无 review_data 的 `SUCCESS`）时自动入队
  `run_task_report`（`REPORT_ENABLED` + `REPORT_TASK_HOOK` 守卫；`prev == status` 不触发，
  防重复）；报告就地覆盖写 `result_data["report"]`（幂等，手动重新生成同语义）。
- **审核重跑链上的中间轮次不触发**：仅最终态 REVIEWED 或无 review_data 的 SUCCESS 才报告。
- **run_task_report_impl**：调 report agent（`get_agent("report").run`）→ 幂等落库；
  任何异常降级返回（保留已有报告），绝不抛、不改任务状态（§13 红线）。
"""
import logging

from celery import shared_task
from django.conf import settings
from django.db.models.signals import post_save, pre_save

from apps.agent.agents import get_agent
from apps.foundation.models import TaskResult
from apps.foundation.report_export import render_report_docx

logger = logging.getLogger(__name__)


# ---------------- 主流程 ----------------
def run_task_report_impl(task_id, *, task_brief=None):
    """报告生成入口（供 Celery 信号与手动端点通用）；幂等覆盖写。返回 (task, report|None)。

    任何异常降级（保留已有 report），绝不抛、不改任务状态（§13 红线）。
    """
    try:
        task = TaskResult.objects.get(id=task_id)
    except TaskResult.DoesNotExist:
        return None, None
    agent = get_agent("report")
    if agent is None:
        return task, {"degraded": True, "reason": "report agent 未注册"}
    try:
        report = agent.run(task_id=task.id, module=task.module, task_brief=task_brief)
    except Exception as exc:  # noqa: BLE001 —— 熔断：报告失败保留已有数据，主链路不中断
        logger.exception("report 生成异常（task %s）", task_id)
        return task, {
            "degraded": True,
            "reason": f"报告生成失败：{exc}",
            "existing_report": (task.result_data or {}).get("report"),
        }
    # 仅真报告落盘：降级 dict（agent.run 失败 / 异常路径返回的 {degraded, reason}）
    # 绝不写 Word——否则会用近空白 docx 覆盖此前正常生成的报告（§13 红线：保留已有报告）
    if report and not report.get("degraded"):
        _persist_report_docx(task, report)
    return task, report


def _persist_report_docx(task, report):
    """报告 JSON 落库后同步渲染 Word(.docx) 写入 result_files（§13 交付扩展）。

    - REPORT_DOCX_ENABLED 守卫；缺 python-docx / 渲染 / 写盘失败一律降级跳过
      （报告 JSON 已在库，前端回退 markdown 下载），绝不抛、不改任务状态；
    - 重生成/重跑覆盖写同名 fname，result_files 幂等；
    - 仅改 result_files，status 不变 → 不会误触发 _maybe_dispatch_report。
    """
    try:
        if not getattr(settings, "REPORT_DOCX_ENABLED", True):
            return
        task.refresh_from_db()  # agent 内部已 save result_data["report"]
        fname = f"{task.module}_report_{task.id}.docx"
        out = task.get_result_path(fname)
        if not render_report_docx(report, task, out):
            return
        result_files = dict(task.result_files or {})
        result_files[fname] = str(out)
        task.result_files = result_files
        task.save(update_fields=["result_files"])
        logger.info("Word 报告已落盘：%s", out)
    except Exception:  # noqa: BLE001 —— 熔断：绝不阻断报告主链路
        logger.warning("Word 报告落盘失败（忽略，task %s）", task.id, exc_info=True)


@shared_task(name="apps.agent.tasks.report.run_task_report", max_retries=2)
def run_task_report(task_id):
    """Celery 任务入口（自动信号链）。"""
    run_task_report_impl(task_id)


# ---------------- 信号钩子 ----------------
def _stash_prev_status(sender, instance, **kwargs):
    """pre_save：记录旧 status（post_save 检测是否刚迁移到可交付终态）。"""
    instance._prev_status = None  # noqa: SLF001
    if instance.pk and not instance._state.adding:
        try:
            instance._prev_status = TaskResult.objects.filter(pk=instance.pk) \
                .values_list("status", flat=True).first()  # noqa: SLF001
        except Exception:  # noqa: BLE001 —— 读取失败按无旧值处理（防御）
            instance._prev_status = None  # noqa: SLF001


def _post_review_if_active():
    """review 自动链是否活跃：活跃则 SUCCESS 会被 review 转 REVIEWED，报告应等 REVIEWED。"""
    if not getattr(settings, "REVIEW_ENABLED", True):
        return False
    return getattr(settings, "REVIEW_TASK_HOOK", True)


def _reportable(instance, prev):
    """判定当前保存是否构成「可交付终态迁移」，命中才触发报告（杜绝重复自动生成）。

    - `prev == status`：非状态迁移（如 agent 落 report/result_data 自身的保存）→ 不触发；
    - 迁移到 REVIEWED：审核已终态（review 通过/含结论）→ 报告；
    - 迁移到 PENDING_REVIEW：转人工待定夺但结果已产出（result_files 存在），报告照常生成
      ——人工复核需要报告作为可交付展示载体，不再「直接收尾」（v4 修复：原实现此态不触发，
      前端轮询又只对 success/reviewed 读报告，双重断链导致 pending_review 报告弹窗永远为空）；
    - 迁移到 SUCCESS 且 review 不活跃（REVIEW 关闭/REVIEW_TASK_HOOK 关闭）且无 review_data
      → review 不会再处理，报告；否则（review 活跃）等 REVIEWED，不在此触发（防与审核竞态）。
    """
    if prev == instance.status:
        return False
    if instance.status == TaskResult.Status.REVIEWED:
        return True
    if instance.status == TaskResult.Status.PENDING_REVIEW:
        return True
    if instance.status != TaskResult.Status.SUCCESS:
        return False
    if instance.review_data:
        return False
    if _post_review_if_active():
        return False
    return True


def _maybe_dispatch_report(sender, instance, **kwargs):
    """post_save：任务迁移到可交付终态 → 入队报告生成。"""
    try:
        if not getattr(settings, "REPORT_ENABLED", True):
            return
        if not getattr(settings, "REPORT_TASK_HOOK", True):
            return
        if (instance.result_data or {}).get("_workflow_run_id"):
            return  # WorkflowTool 流水线内任务：由 report 节点同步负责，免信号链双跑
        if (instance.result_data or {}).get("_lead_owned"):
            return  # Lead 编排自有任务：由执行循环可见兜底进程内同步负责，免信号链双跑
        prev = getattr(instance, "_prev_status", None)
        if not _reportable(instance, prev):
            return
        dispatch_report(instance.id)
    except Exception as exc:  # noqa: BLE001 —— 信号异常绝不影响主链路
        logger.warning("报告信号分发失败（忽略）: %s", exc)


def dispatch_report(task_id):
    """入队报告任务（独立函数便于测试打桩）；Redis/Celery 不可用降级同步执行。"""
    try:
        run_task_report.delay(task_id)
    except Exception as exc:  # noqa: BLE001
        logger.warning("报告任务入队失败（降级同步执行）: %s", exc)
        run_task_report_impl(task_id)


def register_signals():
    """注册报告信号（AppConfig.ready() 调用；重复注册由 Django 去重）。"""
    pre_save.connect(_stash_prev_status, sender=TaskResult, weak=False)
    post_save.connect(_maybe_dispatch_report, sender=TaskResult, weak=False)