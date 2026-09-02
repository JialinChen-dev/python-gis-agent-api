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

        # 4.1 v4 §10.7 空面归因（并入「主体遗漏」维度，宏观标准唯一判定面）：
        # R02 空面 → 按 VLM 宏观复核归因，**只接受「合理空」**：
        # - VLM pass 且无「主体遗漏/拓扑断裂」指控（target_missing/topology_break）
        #   → 合理空（影像内无目标 = 主体无遗漏，判定面通过；报告建议用户确认/换图）；
        # - VLM not_meet 或含 target_missing/topology_break 指控 → 异常空
        #   （主体大块漏画或拓扑断裂，宏观不达标 → not_meet，打回）；
        # - VLM 不可用/降级/未启用 → **unattributed（判定依据缺失，不能静默假定合理空）**
        #   → 转用户定夺（pending_review）。
        # 产物文件缺失（R01）不进此归因——系统级异常（连产物都没有），由 review_task 直接转人工。
        empty_attribution = None
        if any((t or {}).get("rule_id") == "R02" for t in triggers):
            if visual is None or vlm_degraded:
                empty_attribution = {
                    "kind": "unattributed",
                    "basis": "空面但 VLM 视觉复核不可用/降级（判定依据缺失），无法严谨归因，交由用户定夺",
                }
            elif visual.get("verdict") == "pass" and not any(
                (i or {}).get("type") in ("target_missing", "topology_break")
                for i in (visual.get("issues") or [])
            ):
                empty_attribution = {
                    "kind": "reasonable_empty",
                    "basis": "VLM 宏观复核通过且无主体遗漏/拓扑断裂指控：影像内未见目标，"
                            "空面属合理结果（判定通过，报告建议用户确认/换图）",
                }
            else:
                empty_attribution = {
                    "kind": "abnormal_empty",
                    "basis": "VLM 宏观归因存在异常（verdict=" + str(visual.get("verdict"))
                            + "，issues=" + str([(i or {}).get("type") for i in (visual.get("issues") or [])])
                            + "）：主体大块漏画/拓扑断裂或影像质量问题（不达标，打回）",
                }

        # 5. 收敛评分（P4：severity 加权）
        score = review_rules.triggers_score(triggers)

        conclusion = None
        if verdict == "pass":
            conclusion = self._conclusion(module, stats)

        return {
            "verdict": verdict,
            "grade": (visual or {}).get("grade") if isinstance(visual, dict) else None,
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
        """把 VLM 宏观问题转为 soft trigger（视觉证据，§10.4 v4）。

        v4 Q5-A「建议实质化」：**只给落地类建议**——
        - 主体遗漏（target_missing）→ 阈值调低（decrease_threshold，模块有阈值参数才落地）；
        - 主体多余（target_extra）→ 阈值调高（increase_threshold）；
        - 宏观形状/拓扑/重心（shape_mismatch/topology_break/centroid_offset）→ 影像/算法固有，
          重跑难治，**不产泛建议**（转 Lead/报告写换图建议）；
        - 描述型（cloud_residue/fragmentation）→ 影像固有特征，仅证据、不产建议。
        """
        out = []
        for issue in visual.get("issues") or []:
            itype = (issue or {}).get("type") or ""
            if itype not in review_rules.VISUAL_ISSUE_ROOT_CAUSE:
                continue  # 未知类型交由 classify_unexpected 转人工，不生成证据 trigger
            root_cause = review_rules.VISUAL_ISSUE_ROOT_CAUSE.get(itype)
            suggestion = None
            if itype == "target_missing":
                suggestion = self._landable_suggestion(module, "decrease_threshold")
            elif itype == "target_extra":
                suggestion = self._landable_suggestion(module, "increase_threshold")
            out.append({
                "rule_id": "V01",
                "name": f"视觉复核：{itype}",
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

    @staticmethod
    def _landable_suggestion(module, action):
        """落地类建议：模块有阈值参数 → params.<field>=<动作>；否则 None（不产泛建议）。"""
        sug, has_param = review_rules.threshold_suggestion(module, action)
        return sug if has_param else None

    def _decide(self, hard, triggers, unexpected, visual, vlm_degraded, stats):
        """verdict 判定（v4 宏观标准 §10.7）：**判定唯一依据 = VLM 视觉宏观复核**。

        - hard（R01 产物缺失等系统级）→ rejected（代码层已提前转人工，此处兜底）；
        - 意外模式（问题类型不在已知集合）→ pending_review（转人工，严谨兜底）；
        - **VLM 不可用/降级 → pending_review（转用户）**：判定依据缺失时不静默放行
          （旧版降级按规则放行已废弃）、也不无据打回——宏观一致性是唯一判定面；
        - VLM verdict==pass → pass（宏观一致即过，写遗留/换图建议）；==not_meet → not_meet
          （宏观级问题才打回）；
        - **统计触发（triggers）不再直接判 not_meet**——只作证据/报告素材
          （v4：影像固有统计特征并入宏观达成度考量，不单独判不达标）。
        """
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
        if vlm_degraded or visual is None:
            # v4 §10.7：判定唯一依据 = VLM 视觉宏观复核；依据缺失 → 转用户定夺，
            # 不静默放行（旧版「VLM 降级按规则放行」已废弃）、也不无据打回。
            return (
                "pending_review",
                "VLM 视觉复核不可用/降级，宏观判定依据缺失，交由用户定夺",
                review_rules.ROOT_CAUSE_UNEXPECTED,
            )
        if visual.get("verdict") == "not_meet":
            return "not_meet", f"VLM 宏观复核不达标：{visual.get('reason') or ''}", (
                review_rules.VISUAL_ISSUE_ROOT_CAUSE.get(
                    ((visual.get("issues") or [{}])[0].get("type") if visual.get("issues") else "") or "",
                    review_rules.ROOT_CAUSE_UNEXPECTED,
                )
            )
        return "pass", visual.get("reason") or "VLM 宏观复核通过（宏观一致性达标）", None

    def _conclusion(self, module, stats):
        """UX4 结论层：一句话结论（模板拼接，无额外 LLM 调用）。

        按几何类型区分度量口径（线结果报长度、面结果报面积），线结果不再
        误述为「面积 0」。
        """
        gj = (stats or {}).get("geojson") or {}
        n = gj.get("feature_count")
        if n is not None:
            kind = gj.get("geom_kind") or "polygon"
            v_key = "length_max" if kind == "line" else "area_max"
            metric = "最大长度" if kind == "line" else "最大面积"
            v = gj.get(v_key)
            return (
                f"审核通过：模块 {module} 检出 {n} 个图斑"
                + (f"，{metric}约 {v:.4g}" if v is not None else "")
                + "，无硬性异常"
            )
        return f"审核通过：模块 {module} 结果无硬性异常"
