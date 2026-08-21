"""planner L0 规则表 + 可规划参数白名单 registry（plan §9.5/§9.6）。

决策引擎 = **L0 规则先行 + LLM 混合**：
- L0（零 LLM，先跑）：① 波段数/传感器 → red_band/nir_band；② 直方图浑浊度分布 →
  min_polygon 区间建议；③ 历史任务 → 同模块参数分布众数；
- LLM 升级触发（`llm_triggers` 任一命中）：规则未命中 / 多字段耦合（algo 与波段联动）/
  历史样本 ≥ PLANNER_MIN_HISTORY 且与规则冲突 / 用户 feedback 修改建议；
- 白名单（PLANNABLE_PARAMS）：白名单外字段一律拒绝（防客户端/LLM 注入任意参数），
  `validate_plan_params` 做字段/类型/范围/enum 校验后注入。

分层：本模块属于 agents/planner/（agent 侧决策数据），tools/ 禁止反向依赖 agents/，
故白名单校验在 agent 侧执行、不在 plan_tools.py 中。
"""
import logging
from collections import Counter

from django.conf import settings

logger = logging.getLogger(__name__)

# water_auto.algo 枚举（与 apps/api/v1/modules/water_auto/serializers.py ALGO_CHOICES 保持同步；
# 此处内联是避免 agents/ → api 反向依赖，plan §2 分层规则）
ALGO_MAP_KEYS = ("CHI", "TSS", "SD", "WBI", "ZD", "HUANG")

# 可规划参数白名单 registry（v1，plan §9.6）：module → {字段: {type, min, max, enum}}
PLANNABLE_PARAMS = {
    "water_auto": {
        "algo": {"type": "str", "enum": ALGO_MAP_KEYS},
        "min_polygon": {"type": "int", "min": 10, "max": 100000},
        "red_band": {"type": "int", "min": 1, "max": 20},
        "nir_band": {"type": "int", "min": 1, "max": 20},
    },
    "leg_occupy_land": {
        "min_polygon": {"type": "int", "min": 10, "max": 100000},
    },
    "leg_ena": {
        "min_polygon_area": {"type": "int", "min": 10, "max": 100000},
    },
    # vgt_des（与 apps/api/v1/modules/vgt_des/serializers.py ALGO 枚举保持同步）：
    # algo 决定输入 TIF 数（runtask=2 双时相 / indextask=1 单时相），串联动检/单时相选型。
    "vgt_des": {
        "algo": {"type": "str", "enum": ("runtask", "indextask")},
    },
}

# 直方图破碎度 → min_polygon 字段映射（各模块字段名不同）
_MIN_POLYGON_FIELD = {
    "water_auto": "min_polygon",
    "leg_occupy_land": "min_polygon",
    "leg_ena": "min_polygon_area",
}

# 破碎度启发式阈值（CV = std/mean）：< LOW → 均质（取大值）；> HIGH → 破碎（取小值）
_TURBIDITY_CV_LOW = 0.2
_TURBIDITY_CV_HIGH = 0.6
# 破碎度 → min_polygon 建议值（均质, 中间, 破碎）；缺省模块回退常规值
_TURBIDITY_MIN_POLYGON = {
    "water_auto": (1500, 500, 200),
    "leg_occupy_land": (1500, 500, 200),
    "leg_ena": (1500, 500, 200),
}
_DEFAULT_TURBIDITY_MIN_POLYGON = (1500, 500, 200)


def plan_field_names(module):
    """返回模块可规划字段列表；模块无白名单返回 []。"""
    return list((PLANNABLE_PARAMS.get(module) or {}).keys())


def _check_value(spec, value):
    """按字段 spec（type/min/max/enum）校验单个值，非法返回 None。

    兼容性：JSON 中整数可能以 float 传输（如 500.0 → 500），仅当无损时接受。
    """
    if spec.get("type") == "int":
        if isinstance(value, bool):
            return None
        if isinstance(value, float):
            if not value.is_integer():
                return None
            value = int(value)
        elif not isinstance(value, int):
            return None
        if spec.get("min") is not None and value < spec["min"]:
            return None
        if spec.get("max") is not None and value > spec["max"]:
            return None
        return value
    if spec.get("type") == "str":
        if not isinstance(value, str):
            return None
        if spec.get("enum") and value not in spec["enum"]:
            return None
        return value
    return None


def validate_plan_params(module, raw_params):
    """白名单校验（§9.6）：只保留白名单内字段，做类型/范围/enum 校验，非法字段剔除。

    返回 (合规 dict, 被剔除的字段列表)。模块无白名单 → 全部剔除（白名单外一律拒绝）。
    """
    specs = PLANNABLE_PARAMS.get(module) or {}
    if not isinstance(raw_params, dict):
        return {}, ["params 非对象"]
    valid, dropped = {}, []
    for key, value in raw_params.items():
        spec = specs.get(key)
        if spec is None:
            dropped.append(key)
            continue
        checked = _check_value(spec, value)
        if checked is None:
            dropped.append(key)
            continue
        valid[key] = checked
    return valid, dropped


def apply_rules(module, metadata=None, histogram=None, history=None):
    """L0 规则（零 LLM，先跑）：返回 (plan_params, reasons)。

    - ① 波段数/传感器 → red_band/nir_band（water_auto，参考 raster._pick_rgb_band_idx）；
    - ② 直方图破碎度（CV）→ min_polygon 区间建议（均质调大 / 破碎调小）；
    - ③ 历史任务 → 可规划字段众数。
    全部失败返回 ({}, [])——由决策引擎判断是否升级 LLM / 跳过规划。
    """
    specs = PLANNABLE_PARAMS.get(module)
    if specs is None:
        return {}, []
    plan, reasons = {}, []

    # ① 波段映射（仅 water_auto：red/nir 参与算法波段计算）
    if module == "water_auto" and isinstance(metadata, dict):
        bands = (metadata.get("sensor") or {}).get("bands") or {}
        red, nir = bands.get("red"), bands.get("nir")
        if red:
            checked = _check_value(specs.get("red_band"), red)
            if checked is not None:
                plan["red_band"] = checked
                reasons.append(f"影像传感器波段映射：红波段=B{checked}")
        if nir:
            checked = _check_value(specs.get("nir_band"), nir)
            if checked is not None:
                plan["nir_band"] = checked
                reasons.append(f"影像传感器波段映射：近红外波段=B{checked}")

    # ② 直方图破碎度 → min_polygon（有直方图信号才建议）
    field = _MIN_POLYGON_FIELD.get(module)
    if field and field in specs and isinstance(histogram, dict):
        bands = histogram.get("bands") or []
        # 优先取红色波段（浑浊度信号最直接）；无 red 标注回退首个波段
        b0 = next(
            (b for b in bands if b.get("index") == (metadata or {}).get("sensor", {}).get("bands", {}).get("red")),
            None,
        ) if isinstance(metadata, dict) else None
        if b0 is None and bands:
            b0 = bands[0]
        if b0:
            mean, std = b0.get("mean") or 0, b0.get("std") or 0
            if mean > 0:
                cv = std / mean
                # 元组语义：(均质大值, 中间值, 破碎小值)
                hi, mid, lo = _TURBIDITY_MIN_POLYGON.get(module, _DEFAULT_TURBIDITY_MIN_POLYGON)
                if cv < _TURBIDITY_CV_LOW:
                    value, note = hi, "影像反射率均质（水域破碎度低），min_polygon 取较大值过滤细碎图斑"
                elif cv > _TURBIDITY_CV_HIGH:
                    value, note = lo, "影像反射率离散（水域破碎度高），min_polygon 取较小值保留细小图斑"
                else:
                    value, note = mid, "影像破碎度中等，min_polygon 取常规值"
                checked = _check_value(specs[field], value)
                if checked is not None:
                    plan[field] = checked
                    reasons.append(note)

    # ③ 历史任务众数（有历史样本才建议）
    recent = (history or {}).get("recent_params") or []
    if recent:
        for key, spec in specs.items():
            if key in plan:
                continue  # 规则①/②已产出，历史众数不覆盖
            values = [
                p.get(key) for p in recent
                if isinstance(p, dict) and p.get(key) is not None
                and not isinstance(p.get(key), bool)
            ]
            if not values:
                continue
            top, cnt = Counter(values).most_common(1)[0]
            checked = _check_value(spec, top)
            if checked is None:
                continue
            plan[key] = checked
            reasons.append(f"历史任务众数：{key}={top}（{cnt}/{len(values)} 次出现）")
    return plan, reasons


def _history_mode(module, history, key):
    """取历史样本中某字段的众数；无样本/无该字段返回 None。"""
    recent = (history or {}).get("recent_params") or []
    values = [
        p.get(key) for p in recent
        if isinstance(p, dict) and p.get(key) is not None and not isinstance(p.get(key), bool)
    ]
    if not values:
        return None
    return Counter(values).most_common(1)[0][0]


def llm_triggers(module, rule_params, metadata=None, histogram=None, history=None,
                 feedback=None, quality=None):
    """LLM 升级触发判断（§9.5，任一命中返回非空触发理由列表）。

    ① 规则未命中（无历史/直方图无信号且规则未产出任何字段）；
    ② 多字段耦合（water_auto 的 algo 与 red/nir 联动，规则不产 algo）；
    ③ 历史样本 ≥ PLANNER_MIN_HISTORY 且规则与历史冲突（规则建议 ≠ 历史众数）；
    ④ 用户确认点 feedback 提出修改建议；
    ⑤ 影像质量异常（云量 >20% 或有效像元 <60%）→ 升级 LLM 提示质量影响与降级策略
      （L0 不硬编码算法结论，怕拍脑袋）。
    """
    triggers = []
    specs = PLANNABLE_PARAMS.get(module) or {}
    recent = (history or {}).get("recent_params") or []
    min_hist = getattr(settings, "PLANNER_MIN_HISTORY", 5)

    # ② algo 联动（water_auto）：algo 决定波段组合，规则只做波段映射不产 algo
    if module == "water_auto" and "algo" in specs and "algo" not in rule_params:
        triggers.append("water_auto 的 algo 与波段联动，需 LLM 权衡算法选型")

    # ① 规则未命中：无直方图信号且无历史样本，且规则产出为空 → 升级
    if not rule_params:
        no_signal = not (histogram and histogram.get("bands"))
        if no_signal and not recent:
            triggers.append("直方图无信号且无历史样本，规则未命中，需 LLM 推断")
        elif no_signal:
            triggers.append("直方图无信号，规则仅能依赖历史，需 LLM 补充推断")

    # ③ 历史样本充足且规则与历史冲突
    if len(recent) >= min_hist and rule_params:
        conflicts = []
        for key, value in rule_params.items():
            mode = _history_mode(module, history, key)
            if mode is not None and mode != value:
                conflicts.append(f"{key}: 规则={value} vs 历史众数={mode}")
        if conflicts:
            triggers.append("历史样本充足且与规则建议冲突，需权衡：" + "；".join(conflicts))

    # ④ 用户反馈
    if feedback:
        triggers.append(f"用户反馈修改建议：{feedback}")

    # ⑤ 影像质量异常（云量 >20% 或有效像元 <60%）→ 升级 LLM 权衡质量影响与降级策略
    if isinstance(quality, dict):
        cloud = quality.get("cloud_ratio")
        valid = quality.get("valid_ratio")
        if cloud is not None and cloud > 0.20:
            triggers.append(
                f"影像云量偏高（{cloud:.0%}），算法结果可能失真，需 LLM 权衡参数与降级策略"
            )
        elif valid is not None and valid < 0.60:
            triggers.append(
                f"影像有效像元不足（{valid:.0%}），无数据/坏像元占比高，需 LLM 权衡参数与降级策略"
            )
    return triggers


def merge_plan_params(llm_params, plan_params, module):
    """合并执行参数（§9.6，用户需求对齐修订）：**用户/Lead 提取优先，planner 只补未指定项**。

    - `plan_params`（planner 输出）过白名单校验——防 planner/LLM 注入任意参数；
    - `llm_params`（Lead 解析出的算法参数，已过 schema 白名单，如 province/area_name）
      原样保留，不整体过可规划白名单（否则会误剔除合法算法参数）。
    - 优先级默认 `"user"`：`{**plan_params, **llm_params}`——即用户/Lead**已明确**指定的字段
      （含 algo/red_band 等）不被 planner 历史众数/影像推断覆盖；planner 只补 `llm_params`
      未出现的影像驱动字段。`PLANNER_PRIORITY="planner"` 时回退原「规划值优先」`{**llm_params, **plan_params}`。
    返回 (merged, dropped)；dropped 为 plan_params 中被剔除的字段列表。
    """
    valid_plan, dropped = validate_plan_params(module, plan_params or {})
    base = dict(llm_params or {})
    if _priority() == "planner":
        merged = {**base, **valid_plan}
    else:
        merged = {**valid_plan, **base}
    return merged, dropped


def _priority() -> str:
    """合并优先级：`PLANNER_PRIORITY`（"user" 默认 | "planner"）。"""
    return str(getattr(settings, "PLANNER_PRIORITY", "user") or "user").lower()
