"""serializer → JSON Schema 生成器。

把各算法模块的 DRF serializer 字段定义转成 Function Calling 用的 JSON Schema，
让大模型提取自然语言参数时遵守结构化输出（比自由文本 JSON 更可靠、更便宜、可即时更新）。

约定：`input_files` 等文件字段不进 schema —— TIF 文件由前端从本地选择上传，
LLM 只负责产出参数片段（bbox / output_name / 模块专属字段），前端再组装 multipart 提交。
"""
from importlib import import_module

from rest_framework import serializers

from apps.api.v1.common.serializers import BaseProcessSerializer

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
    """从 apps.api.v1.modules.<module>.serializers 中找出唯一的 BaseProcessSerializer 子类。"""
    mod = import_module(f"apps.api.v1.modules.{module_key}.serializers")
    for attr in vars(mod).values():
        if isinstance(attr, type) and attr is not BaseProcessSerializer and issubclass(attr, BaseProcessSerializer):
            return attr
    raise KeyError(f"模块 {module_key} 未找到进程序列化器")


def field_to_json_schema(field, name):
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

    return schema


def serializer_to_json_schema(serializer_class):
    """生成模块参数 JSON Schema（不含文件字段），供 extract_params 工具使用。"""
    properties = {}
    required = []
    for name, field in serializer_class().fields.items():
        if name == "input_files":
            continue
        sub = field_to_json_schema(field, name)
        if sub is None:
            continue
        properties[name] = sub
        if getattr(field, "required", False):
            required.append(name)
    return {
        "type": "object",
        "properties": properties,
        "required": required,
        "additionalProperties": False,
    }


def module_schema(module_key: str) -> dict:
    """按模块 key 生成参数 schema。"""
    return serializer_to_json_schema(get_module_serializer_class(module_key))


def module_required_fields(module_key: str) -> list:
    """模块参数中必填的字段名（serializer 层强制 + 语义强制）。"""
    serializer_class = get_module_serializer_class(module_key)
    fields = {
        name for name, f in serializer_class().fields.items()
        if name != "input_files" and getattr(f, "required", False)
    }
    fields.update(SEMANTIC_REQUIRED.get(module_key, []))
    return sorted(fields)
