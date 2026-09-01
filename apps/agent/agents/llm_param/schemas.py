"""serializer → JSON Schema 生成器。

把各算法模块的 DRF serializer 字段定义转成 Function Calling 用的 JSON Schema，
让大模型提取自然语言参数时遵守结构化输出（比自由文本 JSON 更可靠、更便宜、可即时更新）。

约定：`input_files` 等文件字段不进 schema —— TIF 文件由前端从本地选择上传，
LLM 只负责产出参数片段（bbox / output_name / 模块专属字段），前端再组装 multipart 提交。
"""
from importlib import import_module

from django.conf import settings
from rest_framework import serializers

from apps.foundation.geo.ref_vector import REF_MODEL_TYPES, query_ref_candidates, ref_field_names

# 11 个算法模块的元数据（供 select_module 工具与系统提示词使用）
MODULES = [
    {"key": "water_auto", "label": "水质自动反演", "desc": "叶绿素/悬浮固体/透明度/水华/浊度/黄藻识别", "min_files": 1},
    {"key": "black_water", "label": "黑臭水体识别", "desc": "NDWI 水体检测 + 黑臭程度判定", "min_files": 1},
    {"key": "leg_ena", "label": "水面侵占分析", "desc": "结合水面参照矢量检测侵占图斑", "min_files": 1},
    {"key": "leg_occupy_land", "label": "耕地侵占分析", "desc": "结合耕地红线检测违法侵占", "min_files": 1},
    {"key": "leg_tsm", "label": "悬浮泥沙反演", "desc": "悬浮泥沙浓度 + 非法排污监测", "min_files": 1},
    {"key": "atmos_trace", "label": "大气污染痕迹分析", "desc": "污染轮廓贴合度分析", "min_files": 1},
    {"key": "forest_land_optics", "label": "林地光学变化检测", "desc": "双时相 CVA / 单时相 RL 变化检测", "min_files": 2, "max_files": 2},
    {"key": "vgt_des", "label": "植被退化/沙漠化分析", "desc": "双时相变化检测 / 单时相指标分析", "min_files": 1},
    {"key": "clip_connectfunc", "label": "河流连通域分析", "desc": "河流参照矢量裁剪 + 连通域计算", "min_files": 1},
    {"key": "est_ph", "label": "土壤 pH 估算", "desc": "基于多时相 Sentinel-2 反演土壤 pH", "min_files": 2},
    {"key": "sea_ea", "label": "海域要素分析", "desc": "海域遥感要素分析", "min_files": 1},
]
MODULE_MAP = {m["key"]: m for m in MODULES}

# 语义上必传但在 serializer 层未强制（required=False）的字段 —— 依赖 PostGIS 参照矢量
# 与 docs/接口测试请求指南.md「各模块请求明细」必传参数列对齐
SEMANTIC_REQUIRED = {
    "clip_connectfunc": ["province", "name"],
    "forest_land_optics": ["province", "area_name"],
    "leg_ena": ["province", "area_name"],
    "leg_occupy_land": ["province", "area_name"],
    "vgt_des": ["province", "areaname", "algo"],
}


def get_module_serializer_class(module_key: str):
    """从 apps.api.v1.modules.<module>.serializers 中找出唯一的「进程序列化器」。

    判据（duck-typing，避免 agent 层反向 import api 层的 BaseProcessSerializer）：
    类声明了 input_files 字段、带 allowed_extensions 属性，且定义在本模块
    serializers 文件内（排除 import 进来的基类）。
    """
    mod = import_module(f"apps.api.v1.modules.{module_key}.serializers")
    for attr in vars(mod).values():
        if not (isinstance(attr, type) and issubclass(attr, serializers.Serializer)):
            continue
        # 兼容不同 DRF 版本的声明字段容器（_declared_fields / declared_fields）
        declared = getattr(attr, "_declared_fields", None)
        if declared is None:
            declared = getattr(attr, "declared_fields", {})
        if (
            "input_files" in (declared or {})
            and hasattr(attr, "allowed_extensions")
            and attr.__module__ == mod.__name__
        ):
            return attr
    raise KeyError(f"模块 {module_key} 未找到进程序列化器")


def _ref_enum(module_key, field_name):
    """取参照模块省份/区域字段的候选枚举；非参照模块/DB 不可用返回 None（降级普通 string）。

    仅对 REF_MODEL_TYPES 中模块的省份字段与区域字段（按 REF_FIELD_NAMES 判定，规避
    `name` 等通用字段名的歧义）注入枚举；超过 REF_DICT_MAX_ENUM 截断。
    """
    if not getattr(settings, "REF_DICT_ENABLED", True):
        return None
    if module_key not in REF_MODEL_TYPES or not REF_MODEL_TYPES.get(module_key):
        return None
    prov_field, name_field = ref_field_names(module_key)
    if field_name not in (prov_field, name_field):
        return None
    cands = query_ref_candidates(model_type=REF_MODEL_TYPES[module_key])
    values = cands.get("provinces", []) if field_name == prov_field else cands.get("names", [])
    if not values:
        return None
    if len(values) > getattr(settings, "REF_DICT_MAX_ENUM", 30):
        values = values[: getattr(settings, "REF_DICT_MAX_ENUM", 30)]
    return values


def field_to_json_schema(field, name, module_key=None):
    """单个 DRF 字段 → JSON Schema 片段；文件类字段返回 None（跳过）。"""
    if isinstance(field, (serializers.FileField, serializers.ListField)):
        return None

    schema = {}
    if isinstance(field, serializers.ChoiceField):
        schema["type"] = "string"
        schema["enum"] = [str(k) for k in field.choices.keys()]
    elif isinstance(field, serializers.BooleanField):
        schema["type"] = "boolean"
    elif isinstance(field, serializers.IntegerField):
        schema["type"] = "integer"
        if field.min_value is not None:
            schema["minimum"] = field.min_value
        if field.max_value is not None:
            schema["maximum"] = field.max_value
    elif isinstance(field, serializers.FloatField):
        schema["type"] = "number"
        if field.min_value is not None:
            schema["minimum"] = field.min_value
        if field.max_value is not None:
            schema["maximum"] = field.max_value
    elif isinstance(field, serializers.URLField):
        schema["type"] = "string"
        schema["format"] = "uri"
    elif isinstance(field, serializers.CharField):
        schema["type"] = "string"
    else:
        return None

    if field.help_text:
        schema["description"] = field.help_text

    if name == "bbox":
        schema["type"] = "string"
        schema["pattern"] = (
            r"^\s*-?\d+(\.\d+)?\s*,\s*-?\d+(\.\d+)?\s*,\s*-?\d+(\.\d+)?\s*,\s*-?\d+(\.\d+)?\s*$"
        )
        schema["description"] = (
            (schema.get("description") or "")
            + " 四段经纬度 minlon,minlat,maxlon,maxlat（逗号分隔，EPSG:4326）；"
            "缺省按全幅处理。请基于用户描述的地理区域推断近似坐标，可先调用 lookup_region 查地名范围。"
        )

    if module_key and name in ("province", "area_name", "areaname", "name"):
        enum_values = _ref_enum(module_key, name)
        if enum_values:
            schema["enum"] = enum_values
            schema["description"] = (
                (schema.get("description") or "")
                + f" 该值必须取自数据库参照库中的精确值，一字不差，不得编造；"
                "若所需值不在以上枚举中，请先调用 lookup_ref_region 检索后再填写。"
            )
        elif module_key in REF_MODEL_TYPES and REF_MODEL_TYPES.get(module_key):
            _, name_field = ref_field_names(module_key)
            schema["description"] = (
                (schema.get("description") or "")
                + f" 字段名（JSON key）必须与 schema 属性名逐字一致（本模块区域字段为「{name_field}」），"
                "值应取自数据库参照库。"
            )

    return schema


def serializer_to_json_schema(serializer_class, module_key=None):
    """生成模块参数 JSON Schema（不含文件字段），供 extract_params 工具使用。

    `required` 除 serializer 层强制字段外，还并入 `SEMANTIC_REQUIRED`——参照模块的
    province/区域字段虽在 serializer 层 `required=False`（故 schema 描述层不强制），
    但依赖 PostGIS 参照矢量（VLM 面精修 + 下游算法 create_shp 都要用），缺失会直接
    导致精修/算法失败，故在 Function Calling 结构化输出层**结构性强制**必填，由模型
    从枚举/lookup_ref_region 补足。仅并入存在于 properties 的字段（规避字段名差异）。
    """
    properties = {}
    required = []
    for name, field in serializer_class().fields.items():
        if name == "input_files":
            continue
        sub = field_to_json_schema(field, name, module_key=module_key)
        if sub is None:
            continue
        properties[name] = sub
        if getattr(field, "required", False):
            required.append(name)
    for name in SEMANTIC_REQUIRED.get(module_key, []):
        if name in properties and name not in required:
            required.append(name)
    return {
        "type": "object",
        "properties": properties,
        "required": required,
        "additionalProperties": False,
    }


def module_schema(module_key: str) -> dict:
    """按模块 key 生成参数 schema。"""
    return serializer_to_json_schema(get_module_serializer_class(module_key), module_key=module_key)


def module_required_fields(module_key: str) -> list:
    """模块参数中必填的字段名（serializer 层强制 + 语义强制）。"""
    serializer_class = get_module_serializer_class(module_key)
    fields = {
        name for name, f in serializer_class().fields.items()
        if name != "input_files" and getattr(f, "required", False)
    }
    fields.update(SEMANTIC_REQUIRED.get(module_key, []))
    return sorted(fields)


# 各模块工作流委派表（delegates）—— 经算法实际消费点核实（见 开发文档.md「模块差异化工作流」）。
# - `vlm_vector` 仅在算法消费 PG 参照/`refine_vector`（create_shp→参照矢量作掩膜）时有意义；
# - `planner` 仅在模块有影像驱动参数（PLANNABLE_PARAMS v1）时有意义；
# - `sea_ea`（U-Net 权重缺失）**显式排除**出工作流适配：delegates 置 None（区别于
#   「空列表=无委派」），module_workflow_profile 据此返回 excluded=True 供消费方区分。
_MODULE_DELEGATES = {
    "atmos_trace": [], "black_water": [],          # 全幅、无参照、无影像驱动参数
    "clip_connectfunc": ["vlm_vector"],            # 需 PG 参照，无 planner 参数
    "est_ph": [],                                  # 全幅多时相反演、无参照
    "forest_land_optics": ["vlm_vector"],          # 需 PG 参照（林地破坏掩膜），judgefunction/meter 非影像驱动
    "leg_ena": ["planner", "vlm_vector"],          # 需参照 + min_polygon_area 可规划
    "leg_occupy_land": ["planner", "vlm_vector"],  # 需参照 + min_polygon 可规划
    "leg_tsm": ["vlm_vector"],                     # 参照可选（province），无 planner 参数
    "vgt_des": ["planner", "vlm_vector"],          # 参照可选 + algo 可规划，按张数自动切
    "water_auto": ["planner", "vlm_vector"],       # PG 参照（水体掩膜）+ algo/波段 可规划
    "sea_ea": None,                                # 显式排除（U-Net 权重缺失，未适配工作流）
}


def module_workflow_profile(module_key: str) -> dict:
    """每模块工作流配置：min_files / max_files / delegates（委派哪些子 agent）。

    excluded=True 表示模块被显式排除出工作流适配（sea_ea），与「delegates=[]
    无委派」语义可区分；供前端门禁（TIF 张数）、计划卡步骤展示、执行委派
    （_build_todo / _ensure_guaranteed_delegation / _parse 兜底 steps）统一消费，
    one-source-of-truth。
    """
    m = MODULE_MAP.get(module_key)
    if m is None:
        return {"min_files": 1, "max_files": None, "delegates": [], "excluded": False}
    raw = _MODULE_DELEGATES.get(module_key)
    return {
        "min_files": m["min_files"],
        "max_files": m.get("max_files"),
        "delegates": list(raw or []),
        "excluded": module_key in _MODULE_DELEGATES and raw is None,
    }
