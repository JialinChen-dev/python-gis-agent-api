"""L0 规则引擎：智能大气校正选型（阶段零 P0_A3，A0 的工具，纯规则零 LLM 调用）。

输入 TIF 元数据 + 地理提示 → 决策 6S / FLAASH / ACOLITE 选型与参数。
本模块只负责「选型决策」，实际执行走 atmos.py 的可插拔执行器注册表（当前占位）。

选型依据（业务启发式，可审计）：高光谱（≥30 波段）→ FLAASH（ENVI 高光谱专用）；
内陆水体 → ACOLITE（Vanhellemont & Ruddick，内陆/近岸水体专用）；
其余 → 6S（6S 辐射传输模型通用，见 6S User Guide）。默认参数（aerosol_model/
AOD/water_vapor/ozone/visibility）为可被真实执行器覆盖的初值；`_atmospheric_model`
纬度带划分参考 6S 标准大气模型。接入真实 6S 时，模型名需匹配其二进制约定。
"""


def select_atm_corrector(meta: dict, location=None) -> dict:
    """根据元数据与地理提示输出大气校正选型。

    location: {"name", "water_type": "inland"|"coastal", "bbox": [..]} 或 None。
    返回 {corrector, executed:False, reason, confidence, params, notes}。
    """
    corrector, reason, confidence = _choose_corrector(meta, location)
    params = _derive_params(meta, location)
    notes = []
    solar_zenith = params.get("solar_zenith")
    if solar_zenith is None:
        notes.append("TIF 元数据缺少 Solar_Zenith，执行器需自行补读或使用默认值")
    elif solar_zenith > 60:
        notes.append("低太阳高度角，校正置信度降低，建议复核")
    elif solar_zenith < 20:
        notes.append("高太阳高度角，校正条件良好")
    return {
        "corrector": corrector,
        "executed": False,
        "reason": reason,
        "confidence": confidence,
        "params": params,
        "notes": notes,
    }


def _choose_corrector(meta: dict, location):
    """L0 规则矩阵（优先级从高到低）：高光谱 → FLAASH；内陆水体 → ACOLITE；默认 → 6S。"""
    count = meta.get("count") or 0
    water_type = (location or {}).get("water_type") if isinstance(location, dict) else None
    if count >= 30:
        return "FLAASH", "高光谱传感器（波段数≥30），选 FLAASH（高光谱专用）", "high"
    if water_type == "inland":
        return "ACOLITE", "内陆水体场景，选 ACOLITE（内陆水体专用）", "high"
    return "6S", "默认：非内陆水体/非高光谱，选 6S（通用辐射传输）", "medium"


def _derive_params(meta: dict, location) -> dict:
    """从元数据/地理提示推导校正参数（初值，未来执行器可覆盖）。"""
    solar_zenith = meta.get("solar_zenith")
    lat = _center_latitude(meta, location)
    return {
        "solar_zenith": solar_zenith,
        "atmospheric_model": _atmospheric_model(lat),
        "aerosol_model": "continental",
        "aerosol_optical_depth": 0.2,
        "water_vapor": 1.5,
        "ozone": 0.30,
        "visibility": 23.0,
        "surface_elevation": 0,
        "water_type": (
            (location or {}).get("water_type") or "general"
        ) if isinstance(location, dict) else "general",
    }


def _center_latitude(meta: dict, location):
    """取中心纬度：优先 location.bbox，其次 meta.bounds_4326；不可得返回 None。"""
    if isinstance(location, dict):
        bbox = location.get("bbox")
        if isinstance(bbox, (list, tuple)) and len(bbox) == 4:
            try:
                return (float(bbox[1]) + float(bbox[3])) / 2
            except (TypeError, ValueError):
                pass
    b = meta.get("bounds_4326")
    if b and len(b) == 4:
        try:
            return (float(b[1]) + float(b[3])) / 2
        except (TypeError, ValueError):
            return None
    return None


def _atmospheric_model(latitude):
    """按纬度选择 6S 大气模型；纬度不可得用中纬度夏季默认。"""
    if latitude is None:
        return "midlatitude_summer"
    lat = abs(float(latitude))
    if lat < 23.5:
        return "tropical"
    if lat < 45:
        return "midlatitude_summer"
    if lat < 60:
        return "midlatitude_winter"
    return "subarctic"
