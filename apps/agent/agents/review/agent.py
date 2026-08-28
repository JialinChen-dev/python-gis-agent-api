# -*- coding: utf-8 -*-
"""Review Agent（plan §10）：审核 + 反思 + 建议，判定与执行分离（A4 只出证据与建议）。

流水线（代码编排，无 LLM 工具循环——审核是确定性管道 + 单次 VLM 调用，关键决策②）：
1. **统计加载**：`load_statistics`（GeoJSON 面统计 / TIF 栅格统计，失败降级空结构）；
2. **L0 规则**：`expert_rule_check`（注入 `rules.run_l0_checks`，零 LLM，硬错误直接判拒）；
3. **L1 VLM 视觉复核**：无硬错误时 `vlm_visual_review`（渲染图 + 结果面叠加，三分判断 +
   结构化建议合并为同一次调用）；VLM 失败 → 降级回退规则结论（不改判，§10.7 熔断）；
4. **反思合并**：数值类 → 规则建议模板；视觉类 → VLM 建议；意外模式（问题类型不在
   enum）→ 记录 error_patterns + 转人工；
5. **收敛评分**：severity 加权 score（P4，供循环控制器判收敛/恶化）。

返回 §10.5 reflection dict；任何异常 → 降级返回，绝不抛（主链路永不中断）。
"""
import logging

from django.conf import settings

from ..base import BaseAgent
from . import rules as review_rules

logger = logging.getLogger(__name__)

_AGENT = "review"


class ReviewAgent(BaseAgent):
    name = _AGENT
    description = (
        "审核-反思-建议：L0 规则硬校验 + VLM 视觉复核，输出证据（triggers）与结构化"
        "建议（suggestions），不执行重跑（由 planner 消化）"
    )
    tool_names = (
        "load_statistics", "expert_rule_check", "vlm_visual_review", "mark_pending_review",
    )
    # 不参与 Lead 委派确认（review 由审核循环任务链调用，非用户可委派步骤）
    requires_approval = False

    @property
    def model(self):
        return (
            getattr(settings, "REVIEW_MODEL", None)
            or getattr(settings, "LLM_VISION_MODEL", None)
            or getattr(settings, "LLM_MODEL", None)
        )

    def run(self, *, task_id=None, module=None, cancel_check=None):
        """审核流水线入口。返回 reflection dict：
        {verdict, round, triggers, root_cause, suggestions, convergence, degraded,
         reason, conclusion, visual}
        """
        from apps.foundation.models import TaskResult

        try:
            task = TaskResult.objects.get(id=task_id)
        except TaskResult.DoesNotExist:
            return {"verdict": "pending_review", "degraded": True,
                    "reason": f"任务 {task_id} 不存在，转人工"}
        module = module or task.module
        tools = {t.name: t for t in self._tools}

        try:
            return self._review(task, module, tools, cancel_check=cancel_check)
        except Exception as exc:  # noqa: BLE001 —— 熔断：审核失败绝不中断主链路
            logger.exception("review agent 审核异常（降级转人工）")
            return {
                "verdict": "pending_review",
                "round": task.refine_rounds,
                "triggers": [],
                "root_cause": review_rules.ROOT_CAUSE_UNEXPECTED,
                "suggestions": [],
                "convergence": {"score": 0.0},
                "degraded": True,
                "reason": f"审核内部异常：{exc}",
                "conclusion": None,
                "visual": None,
            }

    # ---------------- 流水线 ----------------
    def _review(self, task, module, tools, cancel_check=None):
        ctx = {"task_id": task.id, "module": module, "cancel_check": cancel_check}

        # 1. 统计加载（失败降级空结构）
        stats = {}
        load_tool = tools.get("load_statistics")
        if load_tool is not None:
            res = load_tool.run({"task_id": task.id}, ctx)
            if isinstance(res, dict) and "error" not in res:
                stats = res

        # 2. L0 规则（零 LLM）
        triggers = []
        rule_tool = tools.get("expert_rule_check")
        if rule_tool is not None:
            res = rule_tool.run({"module": module, "stats": stats}, ctx)
            if isinstance(res, list):
                triggers = res
        hard = any(t.get("severity") == "hard" for t in triggers)

        visual = None
        vlm_degraded = False
        unexpected = []
        if not hard and getattr(settings, "REVIEW_VLM_ENABLED", True):
            vlm_tool = tools.get("vlm_visual_review")
            if vlm_tool is not None:
                visual = vlm_tool.run({"task_id": task.id, "stats": stats}, ctx)
                if not isinstance(visual, dict) or visual.get("degraded") or "error" in visual:
                    vlm_degraded = True
                    visual = None
                else:
                    triggers += self._visual_triggers(visual, module)
                    unexpected = review_rules.classify_unexpected(
                        triggers, visual.get("issues"),
                    )
                    for uc in unexpected:
                        review_rules.record_unexpected(module, uc)

        # 3. 反思合并 → 建议（规则模板 + VLM 建议）
        suggestions = []
        for t in triggers:
            s = t.get("suggestion")
            if isinstance(s, dict) and s.get("action"):
                suggestions.append(s)
        if visual:
            for s in visual.get("suggestions") or []:
                if isinstance(s, dict) and s.get("action"):
                    # 归一化：VLM 输出可能缺 source，强制标记 vlm（来源审计/防抖动依赖）
                    s = {**s, "source": s.get("source") or "vlm"}
                    if s not in suggestions:
                        suggestions.append(s)

        # 4. 判定（verdict）
        verdict, reason, root_cause = self._decide(
            hard, triggers, unexpected, visual, vlm_degraded, stats,
        )

        # 4.1 v3 §10.7 空面归因（Q9 严谨性硬要求）：R02 空面必须区分「合理空（影像无目标，
        # 正常无问题）」vs「异常空（算法/参数漏检或影像质量问题）」，且**判断必须严谨细致**。
        # - VLM 可用且 verdict=normal 且无 missed_feature 指控 → 合理空（可接受，报告建议换图）；
        # - VLM 指控漏检/视觉异常（missed_feature/光照/遮挡）→ 异常空（Lead 决策：有落地参数才重跑）；
        # - VLM 不可用/降级/未启用 → **unattributed（不能静默假定合理空）**：由 Lead 转用户定夺。
        # 产物文件缺失（R01）不进此归因——它是系统级异常（连产物都没有），由 review_task 直接转人工。
        empty_attribution = None
        if any((t or {}).get("rule_id") == "R02" for t in triggers):
            if visual is None:
                empty_attribution = {
                    "kind": "unattributed",
                    "basis": "空面但 VLM 视觉复核不可用/未启用，无法严谨归因，交由 Lead/用户裁决",
                }
            elif visual.get("verdict") == "normal" and not any(
                (i or {}).get("type") == "missed_feature" for i in (visual.get("issues") or [])
            ):
                empty_attribution = {
                    "kind": "reasonable_empty",
                    "basis": "VLM 复核正常且无漏检指控：影像内未见目标，空面属合理结果（可接受，报告建议用户确认/换图）",
                }
            else:
                empty_attribution = {
                    "kind": "abnormal_empty",
                    "basis": "VLM 视觉归因存在异常（verdict=" + str(visual.get("verdict"))
                            + "，issues=" + str([(i or {}).get("type") for i in (visual.get("issues") or [])])
                            + "）：疑似算法/参数漏检或影像质量问题",
                }

        # 5. 收敛评分（P4：severity 加权）
        score = review_rules.triggers_score(triggers)

        conclusion = None
        if verdict == "pass":
            conclusion = self._conclusion(module, stats)

        return {
            "verdict": verdict,
            "round": task.refine_rounds,
            "triggers": triggers,
            "root_cause": root_cause,
            "suggestions": suggestions,
            "convergence": {"score": score},
            "degraded": bool(vlm_degraded),
            "reason": reason,
            "conclusion": conclusion,
            "visual": visual,
            "empty_attribution": empty_attribution,
        }

    def _visual_triggers(self, visual, module):
        """把 VLM issues 转为 soft trigger（视觉类归因，§10.4），suggestion 取自 VLM 或回退。"""
        out = []
        vlm_suggestions = [s for s in (visual.get("suggestions") or []) if isinstance(s, dict)]
        for issue in visual.get("issues") or []:
            itype = (issue or {}).get("type") or ""
            root_cause = review_rules.VISUAL_ISSUE_ROOT_CAUSE.get(
                itype, review_rules.ROOT_CAUSE_UNEXPECTED,
            )
            suggestion = next(
                (s for s in vlm_suggestions if s.get("action")), None
            )
            if suggestion is None:
                suggestion = {
                    "target": "region", "action": "redetect_region",
                    "confidence": "medium", "source": "vlm",
                }
            out.append({
                "rule_id": "V01",
                "name": f"视觉复核：{itype or '未知问题'}",
                "severity": "soft",
                "scope": "visual",
                "evidence": {
                    "bbox": issue.get("bbox"),
                    "description": issue.get("description") or "",
                },
                "root_cause": root_cause,
                "suggestion": suggestion,
            })
        return out

    def _decide(self, hard, triggers, unexpected, visual, vlm_degraded, stats):
        """verdict 判定：hard → rejected；意外 → pending_review；VLM abnormal/
        suspicious → not_meet；normal/降级 → 视规则触发而定。"""
        if hard:
            rc = next((t.get("root_cause") for t in triggers if t.get("severity") == "hard"),
                      review_rules.ROOT_CAUSE_UNEXPECTED)
            return "rejected", f"命中 {sum(1 for t in triggers if t['severity']=='hard')} 条硬错误", rc
        if unexpected:
            return (
                "pending_review",
                f"出现未覆盖的异常模式（{len(unexpected)} 类），转人工确认",
                review_rules.ROOT_CAUSE_UNEXPECTED,
            )
        if triggers:
            return (
                "not_meet",
                f"规则统计异常 {len(triggers)} 条（含视觉 "
                f"{sum(1 for t in triggers if t.get('scope')=='visual')} 条）",
                triggers[0].get("root_cause") or review_rules.ROOT_CAUSE_STAT_ANOMALY,
            )
        if vlm_degraded:
            # 熔断：VLM 失败且无规则触发 → 不改判（§10.7）
            return "pass", "规则无触发；VLM 视觉复核失败已降级（按规则结论放行）", None
        if visual is None:
            return "pass", "规则无触发", None
        if visual.get("verdict") in ("suspicious", "abnormal"):
            return "not_meet", f"VLM 视觉复核：{visual.get('verdict')}", (
                review_rules.VISUAL_ISSUE_ROOT_CAUSE.get(
                    ((visual.get("issues") or [{}])[0].get("type") if visual.get("issues") else "") or "",
                    review_rules.ROOT_CAUSE_UNEXPECTED,
                )
            )
        return "pass", "规则无触发，VLM 视觉复核正常", None

    def _conclusion(self, module, stats):
        """UX4 结论层：一句话结论（模板拼接，无额外 LLM 调用）。"""
        gj = (stats or {}).get("geojson") or {}
        n = gj.get("feature_count")
        if n is not None:
            return (
                f"审核通过：模块 {module} 检出 {n} 个图斑"
                + (f"，最大面积约 {gj['area_max']:.4g}" if gj.get("area_max") is not None else "")
                + "，无硬性异常"
            )
        return f"审核通过：模块 {module} 结果无硬性异常"
