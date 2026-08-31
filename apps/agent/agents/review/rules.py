# -*- coding: utf-8 -*-
"""Review L0 专家规则表 + 归因类型 + 建议模板（plan §10.3/§10.4，P3/P4/P6）。

三级递进审核的 L0 层（零 LLM，先跑）：
- 通用完整性/统计规则（全部模块）；
- 模块物理合理域（`MODULE_PHYSICAL_RANGES`，由 `scripts/extract_physical_clamps.py`
  扫描算法物理钳制生成草案 + 人工确认后增补，P3 冷启动；v1 空表 = 只跑通用规则）；
- 每条规则产出 trigger：{rule_id, name, severity(hard|soft), scope, evidence,
  root_cause, suggestion}。

severity 权重（P4 加权收敛）：hard=3 / soft=1（`SEVERITY_WEIGHT`）。
建议统一按 §10.5 协议结构：{target, action, value?, confidence, source="rule"}。
`expert_rule_check` 工具经构造注入本模块的 `run_l0_checks`（tools 禁反向依赖 agents）。

边界：L0 只对**统计/产物**做确定性判定，绝不输出「数值精度」结论；视觉类交由
VLM（`vlm_visual_review`），判定不准一律转人工（§10.4 VLM 定位）。
"""
import logging

logger = logging.getLogger(__name__)

# ---- 最低交付标准（Lead review 决策门，v3 语义：整体达成度口径，§10.7 修订）----
# 与 L0 规则同源，作为「可接受的交付底线」——**v3 起不再用「条数预算/一票否决」确定性短路**，
# 改由 Lead LLM 按**整体达成度**语义裁决（大体合理、错误率低，主观 ~85%+ 即 meets_minimum=true）：
# - **唯一保留的硬底线 = R01 产物文件缺失**（连产物文件都没有 = 系统级异常，无可交付可言）：
#   review_task 直接转人工，不调 Lead LLM；物理合理域越界（R10）当前空表暂不判，后续增补需人工确认；
# - **R02 空面/无标记降为 soft**：空面常是「影像本身无目标/正常无问题」或影像问题，重跑一般无法
#   优化 → 由 VLM 视觉复核 + Lead LLM **严谨归因**（合理空 vs 异常空）：合理空 → accept + 写报告
#   建议用户确认/换图；异常空 → 仅当有可落地 params_delta 时才 rerun（绝不空转）；
# - **统计/分布软异常（R03-R07）与视觉软异常（V01）并入整体达成度考量，不单独否决**；
#   `MIN_SOFT_BUDGET` 保留但仅作证据/审计参考，不再作短路判据（v2 预算制已弃用）。

# severity 权重（P4 加权收敛）：hard=3 / soft=1（`SEVERITY_WEIGHT`）。
SEVERITY_WEIGHT = {"hard": 3, "soft": 1}
# 最低交付标准下统计软异常（R03-R07）的条数预算（≤ 该值即视为满足最低交付）
MIN_SOFT_BUDGET = 2

# ---- 归因类型（error_patterns 聚合键，§10.8）----
ROOT_CAUSE_EMPTY_RESULT = "empty_result"          # 产物缺失/空面
ROOT_CAUSE_VALUE_OUT_OF_RANGE = "value_out_of_range"
ROOT_CAUSE_STAT_ANOMALY = "stat_anomaly"          # 分布异常（零占比/方差趋零/离群）
ROOT_CAUSE_BOUNDARY_MISALIGNMENT = "boundary_misalignment"
ROOT_CAUSE_CLOUD_RESIDUE = "cloud_residue"
ROOT_CAUSE_MISSED_FEATURE = "missed_feature"
ROOT_CAUSE_FRAGMENTATION = "fragmentation"
ROOT_CAUSE_UNEXPECTED = "unexpected"

# 视觉问题类型 → 归因类型映射（vlm_visual_review 输出问题 enum）
# v4：宏观四维度为判定型；描述型（cloud_residue/fragmentation 影像固有特征）仅作证据，
# 不构成打回依据（verdict 唯一依据 = 宏观一致性，见 review/agent.py:_decide）。
VISUAL_ISSUE_ROOT_CAUSE = {
    # ---- 判定型（宏观四维度）----
    "target_missing": ROOT_CAUSE_MISSED_FEATURE,
    "target_extra": ROOT_CAUSE_STAT_ANOMALY,
    "shape_mismatch": ROOT_CAUSE_BOUNDARY_MISALIGNMENT,
    "topology_break": ROOT_CAUSE_UNEXPECTED,
    "centroid_offset": ROOT_CAUSE_UNEXPECTED,
    # ---- 描述型（影像固有特征，不判不达标）----
    "cloud_residue": ROOT_CAUSE_CLOUD_RESIDUE,
    "fragmentation": ROOT_CAUSE_FRAGMENTATION,
}

# ---- 模块物理合理域（P3 冷启动：v1 空表，由提取脚本草案 + 人工确认增补）----
# 结构：{module: {字段: [min, max]}}；命中越界 → hard trigger。
MODULE_PHYSICAL_RANGES: dict = {}

# 阈值类参数建议候选字段（各模块 schema 字段名；校验不过则退化为 region 建议）
THRESHOLD_PARAM_HINT = {
    "water_auto": "min_polygon",
    "leg_occupy_land": "min_polygon",
    "leg_ena": "min_polygon_area",
}

# 建议动作枚举（§10.4，vlm_visual_review 输出动作）
SUGGESTION_ACTIONS = (
    "decrease_threshold", "increase_threshold", "adjust_boundary",
    "redetect_region", "change_model",
)


def _trigger(rule_id, name, severity, scope, evidence, root_cause, suggestion):
    return {
        "rule_id": rule_id,
        "name": name,
        "severity": severity,
        "scope": scope,
        "evidence": evidence or {},
        "root_cause": root_cause,
        "suggestion": suggestion,
    }


def threshold_suggestion(module, action, value=None, confidence="medium"):
    """构造阈值调整建议（v4 Q5-A「建议实质化」）：仅当模块有阈值参数才落地
    `params.<field>` 建议；**没有可落地参数 → 返回 None（不产泛 region 建议）**。

    返回 (suggestion|None, has_param_target)。old v2 曾退化 `redetect_region`
    泛建议——v4 起删除：拿不出落地改进就只写宏观问题、不空转（§10.7 决策门收口）。
    """
    field = THRESHOLD_PARAM_HINT.get(module)
    if field:
        return {
            "target": f"params.{field}",
            "action": action,
            "value": value,
            "confidence": confidence,
            "source": "rule",
        }, True
    return None, False


def _generic_rules(module):
    """通用规则（全部模块）。返回规则列表：{id, name, severity, scope, check, root_cause, suggestion_factory}。"""
    rules = []

    # R01 产物缺失（硬错误）
    rules.append({
        "id": "R01",
        "name": "产物缺失",
        "severity": "hard",
        "scope": "completeness",
        "root_cause": ROOT_CAUSE_EMPTY_RESULT,
        "check": lambda stats: (
            not stats.get("files") or (stats.get("files") or {}).get("total", 0) == 0
        ),
        "suggestion_factory": lambda m: {
            "target": "region", "action": "redetect_region",
            "confidence": "medium", "source": "rule",
        },
    })

    # R02 空面（v3 起 soft：影像语义，交 VLM/Lead 严谨归因合理空/异常空——不再一票否决）
    rules.append({
        "id": "R02",
        "name": "检出结果为空",
        "severity": "soft",
        "scope": "completeness",
        "root_cause": ROOT_CAUSE_EMPTY_RESULT,
        "check": lambda stats: (
            stats.get("geojson") is not None
            and stats["geojson"].get("feature_count") == 0
        ),
        "suggestion_factory": lambda m: threshold_suggestion(m, "decrease_threshold", confidence="high")[0],
    })

    # R03 含 NaN（软异常 → 疑似，交视觉/人工）
    rules.append({
        "id": "R03",
        "name": "结果含 NaN/无效值",
        "severity": "soft",
        "scope": "statistics",
        "root_cause": ROOT_CAUSE_STAT_ANOMALY,
        "check": lambda stats: bool(
            (stats.get("geojson") or {}).get("has_nan")
            or any(
                (b.get("nan_ratio") or 0) > 0.05
                for b in (stats.get("raster") or {}).get("bands") or []
            )
        ),
        "suggestion_factory": lambda m: {
            "target": "region", "action": "redetect_region",
            "confidence": "medium", "source": "rule",
        },
    })

    # R04 零占比过高（软）：>30% 像元为 0/饱和 → 可能检测失效
    rules.append({
        "id": "R04",
        "name": "零/饱和像元占比过高",
        "severity": "soft",
        "scope": "statistics",
        "root_cause": ROOT_CAUSE_STAT_ANOMALY,
        "check": lambda stats: any(
            (b.get("zero_ratio") or 0) > 0.3
            for b in (stats.get("raster") or {}).get("bands") or []
        ),
        "suggestion_factory": lambda m: {
            "target": "region", "action": "redetect_region",
            "confidence": "medium", "source": "rule",
        },
    })

    # R05 结果「太均匀」（软）：方差趋零 → 可能整幅误判
    rules.append({
        "id": "R05",
        "name": "结果过于均匀（方差趋零）",
        "severity": "soft",
        "scope": "statistics",
        "root_cause": ROOT_CAUSE_STAT_ANOMALY,
        "check": lambda stats: any(
            b.get("std") is not None and b.get("mean") is not None
            and abs(b["mean"]) > 1e-9 and b["std"] / abs(b["mean"]) < 0.02
            for b in (stats.get("raster") or {}).get("bands") or []
        ),
        "suggestion_factory": lambda m: {
            "target": "region", "action": "redetect_region",
            "confidence": "medium", "source": "rule",
        },
    })

    # R06 P95 离群（软）：p95 显著高于均值 → 极值像元/异常块
    rules.append({
        "id": "R06",
        "name": "P95 离群（极值像元异常）",
        "severity": "soft",
        "scope": "statistics",
        "root_cause": ROOT_CAUSE_STAT_ANOMALY,
        "check": lambda stats: any(
            b.get("p95") is not None and b.get("mean") is not None
            and abs(b["mean"]) > 1e-9
            and b["p95"] > 5 * abs(b["mean"])
            for b in (stats.get("raster") or {}).get("bands") or []
        ),
        "suggestion_factory": lambda m: {
            "target": "region", "action": "redetect_region",
            "confidence": "low", "source": "rule",
        },
    })

    # R07 面积离群（软）：矢量最大面 >> 中位面 → 可能误含陆地/异常大块
    rules.append({
        "id": "R07",
        "name": "图斑面积离群",
        "severity": "soft",
        "scope": "statistics",
        "root_cause": ROOT_CAUSE_STAT_ANOMALY,
        "check": lambda stats: (
            (stats.get("geojson") or {}).get("area_median") is not None
            and (stats.get("geojson") or {}).get("area_max") is not None
            and (stats["geojson"]["area_median"] or 1) > 1e-9
            and stats["geojson"]["area_max"] > 50 * stats["geojson"]["area_median"]
        ),
        "suggestion_factory": lambda m: threshold_suggestion(m, "increase_threshold", confidence="low")[0],
    })

    # R08 物理合理域（模块级，P3 草案增补）
    phy = MODULE_PHYSICAL_RANGES.get(module) or {}
    for field, (lo, hi) in phy.items():
        rules.append({
            "id": f"R10_{field}",
            "name": f"{field} 超出物理合理域 [{lo}, {hi}]",
            "severity": "hard",
            "scope": "value_range",
            "root_cause": ROOT_CAUSE_VALUE_OUT_OF_RANGE,
            "check": (lambda f, lo_, hi_: (lambda stats: _field_out_of_range(stats, f, lo_, hi_)))(field, lo, hi),
            "suggestion_factory": lambda m, f=field: {
                "target": f"params.{f}",
                "action": "change_model",
                "confidence": "medium",
                "source": "rule",
            },
        })
    return rules


def _field_out_of_range(stats, field, lo, hi):
    """检查统计 dict 中某字段是否越界（支持 geojson/raster 顶层与 per-band）。"""
    for section in ("geojson", "raster"):
        data = stats.get(section)
        if not isinstance(data, dict):
            continue
        if isinstance(data.get(field), (int, float)) and not isinstance(data.get(field), bool):
            v = data[field]
            if v < lo or v > hi:
                return {"value": v, "limit": [lo, hi]}
        # 逐波段同名统计
        for b in data.get("bands") or []:
            if isinstance(b.get(field), (int, float)) and not isinstance(b.get(field), bool):
                v = b[field]
                if v < lo or v > hi:
                    return {"band": b.get("index"), "value": v, "limit": [lo, hi]}
    return None


def run_l0_checks(module, stats):
    """执行全部 L0 规则，返回 trigger 列表（按 severity 排序 hard 在前）。

    stats 为 load_statistics 输出（结构见 review_tools.load_task_statistics）；
    stats 为 None/空时仅跑产物完整性类规则（check 内部自行处理缺失字段）。
    """
    stats = stats or {}
    triggers = []
    for rule in _generic_rules(module):
        try:
            hit = rule["check"](stats)
        except Exception as exc:  # noqa: BLE001 —— 单条规则失败不阻断其余
            logger.warning("review 规则 %s 执行失败（跳过）: %s", rule["id"], exc)
            continue
        if not hit:
            continue
        evidence = hit if isinstance(hit, dict) else {}
        suggestion = rule["suggestion_factory"](module)
        triggers.append(_trigger(
            rule["id"], rule["name"], rule["severity"], rule["scope"],
            evidence, rule["root_cause"], suggestion,
        ))
    # hard 在前，同 severity 按规则顺序
    triggers.sort(key=lambda t: 0 if t["severity"] == "hard" else 1)
    return triggers


def triggers_score(triggers):
    """加权 trigger 评分（P4）：sum(severity 权重)。"""
    return float(sum(SEVERITY_WEIGHT.get(t.get("severity"), 1) for t in (triggers or [])))


def meets_minimum(triggers, *, soft_budget=None):
    """判定结果是否满足**最低交付标准**（确定性、零 LLM，Lead review 决策门短路用）。

    - 任何硬底线 trigger（R01 产物缺失 / R02 空面 / 物理域越界，severity=hard）→ 不达标；
    - 其余软统计异常（R03-R07）按条数预算 `MIN_SOFT_BUDGET` 判定，未超预算 → 达标；
    - 只计 L0 规则 trigger（source != vlm）；VLM 视觉异常不参与（可修正，照旧升级）。
    返回 {"ok": bool, "blockers": [rule_id], "stats": [rule_id]}。
    """
    budget = soft_budget if soft_budget is not None else MIN_SOFT_BUDGET
    blockers, stats = [], []
    for t in (triggers or []):
        if not isinstance(t, dict):
            continue
        rid = t.get("rule_id") or t.get("id") or ""
        if t.get("severity") == "hard":
            blockers.append(rid)
        elif t.get("severity") == "soft":
            # 统计软异常（R03-R07）与 VLM 视觉软异常（V01，边界轻微错位/漏检）一并计入
            # 预算——都为「大体正确、可交付」考量，未超预算即视为满足最低交付；视觉 soft
            # 同样不视为硬性不达标（用户确认：边界错位/漏检属可接受范围，不拉高门槛）。
            stats.append(rid)
    ok = not blockers and len(stats) <= max(0, budget)
    return {"ok": ok, "blockers": blockers, "stats": stats}


def classify_unexpected(triggers, visual_issues):
    """判断是否「意外模式」（§10.4）：规则未覆盖 + VLM 问题类型不在已知 enum。

    返回 (意外归因类型列表)。命中 → 转人工 + 记录 error_patterns。
    """
    known_issues = set(VISUAL_ISSUE_ROOT_CAUSE)
    unexpected = []
    for issue in visual_issues or []:
        itype = (issue or {}).get("type") or ""
        if itype not in known_issues:
            unexpected.append(itype or "unknown_visual_issue")
    return unexpected


def record_unexpected(module, issue_type, description=""):
    """意外模式记录（§10.8）：ErrorPattern 按归因类型聚合计数；失败静默不阻断。"""
    try:
        from apps.agent.models import ErrorPattern

        msg = f"module={module}"
        if description:
            msg += f" {description}"
        ErrorPattern.record(issue_type or ROOT_CAUSE_UNEXPECTED, message=msg)
    except Exception:  # noqa: BLE001 —— 聚合记录失败不阻断主链路
        logger.warning("error_patterns 记录失败（忽略）: %s", issue_type, exc_info=True)
