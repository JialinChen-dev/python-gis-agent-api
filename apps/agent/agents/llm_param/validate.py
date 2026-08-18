"""param agent 参数预校验（三层防线 L2 归一化兜底 + serializer 校验）。

- `normalize_ref_params`：参照候选对齐（第二层防线，validate_params 前置）——
  字段名方言修正 + 值改写为数据库精确值，未命中返回 {字段: [错误]}；
- `validate_params`：用模块 serializer 校验 LLM 提取的参数（文件字段跳过），
  返回 {字段: [错误]}。

参照候选三层防线 L1（schema 枚举注入，schemas.py）→ L2（本文件）→ L3
（lookup_ref_region 工具）。配置：`REF_DICT_ENABLED` / `REF_DICT_MAX_ENUM`；
DB 不可用全部优雅降级，绝不阻断。
"""
from django.conf import settings
from rest_framework import serializers as drf_serializers
from rest_framework.exceptions import ValidationError

from apps.foundation.geo.ref_vector import (
    REF_MODEL_TYPES,
    normalize_ref_value,
    query_ref_candidates,
    ref_field_names,
)

from .schemas import get_module_serializer_class, module_required_fields


def normalize_ref_params(module_key: str, params: dict) -> dict:
    """参照候选对齐（第二层防线，validate_params 前置）：

    1. 字段名方言修正：LLM 把区域字段串成别名（如 vgt_des 收到 area_name、water_auto
       收到 areaname）时，重写到本模块正确字段名并删除错键 —— 「字段名一字不差」的本地
       代码兜底，不依赖 LLM 忠实遵循提示词；
    2. 值改写：省份/区域值对照数据库候选，精确/归一化/包含匹配命中后原地改写为库中
       精确值，未命中返回 {字段: [错误]}（带候选列表，走 LLM_RETRY 回灌）。

    DB 不可用/无候选时只做字段名修正、值透传（不报错）；返回错误 dict（可为空）。
    """
    if module_key not in REF_MODEL_TYPES or not REF_MODEL_TYPES.get(module_key):
        return {}
    _, name_field = ref_field_names(module_key)
    field_aliases = ("area_name", "areaname", "name")
    for key in list(params.keys()):
        if key in field_aliases and key != name_field:
            if params.get(key) not in (None, "", []):
                params.setdefault(name_field, params[key])
            params.pop(key, None)

    if not getattr(settings, "REF_DICT_ENABLED", True):
        return {}
    cands = query_ref_candidates(model_type=REF_MODEL_TYPES[module_key])
    if not cands.get("provinces") and not cands.get("names"):
        return {}

    errors = {}
    prov_field, name_field = ref_field_names(module_key)
    for field, values in (
        (prov_field, cands.get("provinces", [])),
        (name_field, cands.get("names", [])),
    ):
        raw = params.get(field)
        if raw in (None, ""):
            continue
        exact = normalize_ref_value(raw, values)
        if exact is None:
            sample = "、".join(values[:10]) + ("…" if len(values) > 10 else "")
            errors[field] = [
                f"数据库参照候选中不存在该值，请从候选中选择：{sample}（也可用 lookup_ref_region 检索）"
            ]
        else:
            params[field] = exact
    return errors


def validate_params(module_key: str, params: dict) -> dict:
    """用模块 serializer 校验 LLM 提取的参数（文件相关字段跳过），返回 {字段: [错误]}。"""
    serializer_class = get_module_serializer_class(module_key)
    s = serializer_class()
    errors = normalize_ref_params(module_key, params)

    for name in module_required_fields(module_key):
        if params.get(name) in (None, "", []):
            errors[name] = ["该字段必填，请根据用户描述补充"]

    for name, val in params.items():
        field = s.fields.get(name)
        if field is None:
            # 未知字段：跳过（service 已按 schema 白名单过滤，这里兜底不误报）
            continue
        if isinstance(field, (drf_serializers.FileField, drf_serializers.ListField)):
            continue
        try:
            # 字段级校验（类型/枚举/边界/validators）
            field.run_validation(val)
            # serializer 级校验方法（如 validate_bbox / validate_output_name）
            validator = getattr(s, f"validate_{name}", None)
            if validator is not None:
                validator(val)
        except ValidationError as exc:
            detail = exc.detail
            if isinstance(detail, dict):
                errors[name] = list(detail.values())
            elif isinstance(detail, list):
                errors[name] = detail
            else:
                errors[name] = [str(detail)]

    return errors
