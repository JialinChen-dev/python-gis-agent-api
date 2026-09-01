"""param agent（llm_param）专用工具集（含执行实现）。

- `select_module` / `lookup_region` / `lookup_ref_region` / `search_catalog` /
  `dispatch_image`：机械式执行；依赖的模块目录等数据经构造注入；
- `extract_params`：schema 动态生成（parameters 工厂按 ctx.selected_module 现算），
  执行（白名单过滤 + 参数校验 + 多轮合并）经构造注入 `extractor` —— 编排逻辑留在
  llm_param agent，本文件只提供工具管道，符合「工具自包含、禁止反向依赖 agents/」。

`allowed_agents=("llm_param",)`；`allowed_models=None`（不限文本模型，执行期校验）。
"""
import logging
from datetime import date

from django.conf import settings

from apps.foundation.geo.ref_vector import REF_MODEL_TYPES, query_ref_candidates

from . import gazetteer
from .base import Tool

logger = logging.getLogger(__name__)


# ---------------- 公共参数规整 ----------------
def _coerce_bbox_arg(raw):
    """bbox 字符串/列表 → [minlon,minlat,maxlon,maxlat]；非法返回 None。"""
    if isinstance(raw, str):
        parts = [x.strip() for x in raw.split(",")]
    else:
        parts = list(raw or [])
    try:
        vals = [float(x) for x in parts]
    except (TypeError, ValueError):
        return None
    return vals if len(vals) == 4 else None


def _parse_date_arg(value):
    """'YYYY-MM-DD' → date；非法/空返回 None。"""
    if not value:
        return None
    try:
        return date.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None


def _coerce_cloud_max(value):
    """cloud_max → 0~100 浮点；非数值/越界/None → None（不过滤，避免 LLM 输出字符串把查询打爆）。"""
    if value is None or value == "":
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    return round(max(0.0, min(100.0, num)), 1)


# ---------------- 工具定义 ----------------
class SelectModuleTool(Tool):
    """从模块目录选择最匹配的算法模块；执行时更新 ctx["selected_module"]。"""

    name = "select_module"
    allowed_agents = ("llm_param",)

    def __init__(self, modules):
        # modules: MODULES 目录（[{key,label,desc,min_files}]），由 param agent 注入
        self._modules = list(modules)
        super().__init__(
            name=self.name,
            description="从 11 个遥感算法模块中选择最匹配用户需求的模块",
            parameters={
                "type": "object",
                "properties": {
                    "module": {
                        "type": "string",
                        "enum": [m["key"] for m in self._modules],
                        "description": "模块 key",
                    },
                    "reasoning": {"type": "string", "description": "选择理由（供展示）"},
                },
                "required": ["module"],
            },
            allowed_agents=self.allowed_agents,
        )

    def run(self, args, ctx):
        mkey = args.get("module") or ctx.get("selected_module")
        valid = {m["key"] for m in self._modules}
        if mkey in valid:
            ctx["selected_module"] = mkey
        return {"ok": True, "module": ctx.get("selected_module")}


class LookupRegionTool(Tool):
    """查询行政区划/湖泊水库的近似 bbox（地名表在 tools/gazetteer.py）。"""

    name = "lookup_region"
    allowed_agents = ("llm_param",)

    def __init__(self):
        super().__init__(
            name=self.name,
            description="查询行政区划/湖泊水库的近似经纬度范围，返回 bbox: [minlon,minlat,maxlon,maxlat]（EPSG:4326）",
            parameters={
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "地名关键词，如 太湖、江西"},
                },
                "required": ["name"],
            },
            allowed_agents=self.allowed_agents,
        )

    def run(self, args, ctx):
        return gazetteer.search(args.get("name") or "")


class LookupRefRegionTool(Tool):
    """检索数据库参照矢量库候选（三层防线 L3 工具；DB 不可用返回空候选+提示）。"""

    name = "lookup_ref_region"
    allowed_agents = ("llm_param",)

    def __init__(self):
        valid_modules = [k for k in REF_MODEL_TYPES if REF_MODEL_TYPES.get(k)]
        super().__init__(
            name=self.name,
            description=(
                "检索数据库参照矢量库中实际存在的省份/区域名称候选。"
                "province/area_name 等参照参数必须取自此工具的返回结果（一字不差），"
                "当用户描述的区域不在 extract_params 的枚举中时必须先调用本工具检索"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "module": {
                        "type": "string",
                        "enum": valid_modules,
                        "description": "模块 key",
                    },
                    "keyword": {
                        "type": "string",
                        "description": "区域名称关键词，如 鄱阳湖、江西；留空返回全部候选",
                    },
                },
                "required": ["module"],
            },
            allowed_agents=self.allowed_agents,
        )

    def run(self, args, ctx):
        module = args.get("module")
        if module not in REF_MODEL_TYPES or not REF_MODEL_TYPES.get(module):
            return {"error": f"模块 {module} 无数据库参照"}
        cands = query_ref_candidates(
            model_type=REF_MODEL_TYPES[module],
            keyword=args.get("keyword") or None,
        )
        if not cands.get("pairs"):
            return {
                **cands,
                "notice": "数据库参照候选为空（参照数据未导入或数据库不可用），请如实告知用户无法确认该区域是否存在参照数据",
            }
        return cands


class ExtractParamsTool(Tool):
    """提取算法模块请求参数对象（schema 动态、执行注入）。

    参数工厂 `_parameters(ctx)` 用 ctx.selected_module 现算 schema；执行 `_extractor`
    在 agent 侧实现（白名单过滤 + validate_params + 多轮合并），本文件只做管道。
    """

    name = "extract_params"
    allowed_agents = ("llm_param",)

    def __init__(self, schema_provider, extractor, label_of=None):
        self._schema_provider = schema_provider
        self._extractor = extractor
        self._label_of = label_of or (lambda m: m)
        super().__init__(
            name=self.name,
            description=self._description,
            parameters=self._parameters,
            allowed_agents=self.allowed_agents,
        )

    def _description(self, ctx=None):
        mkey = (ctx or {}).get("selected_module")
        if not mkey:
            return "提取算法模块请求参数对象，字段须完全符合其 JSON Schema"
        label = self._label_of(mkey)
        return f"提取算法模块 {mkey}（{label}）的请求参数对象，字段须完全符合 schema"

    def _parameters(self, ctx=None):
        mkey = (ctx or {}).get("selected_module")
        return self._schema_provider(mkey)

    def run(self, args, ctx):
        return self._extractor(args, ctx)


class SearchCatalogTool(Tool):
    """从影像目录数据库检索与指定范围相交的可用影像。"""

    name = "search_catalog"
    allowed_agents = ("llm_param",)

    def __init__(self):
        super().__init__(
            name=self.name,
            description="从影像目录数据库检索与指定范围相交的可用影像（Sentinel-2 等），返回影像列表（含采集日期/云量/image_id）",
            parameters={
                "type": "object",
                "properties": {
                    "bbox": {"type": "string", "description": "四段经纬度 minlon,minlat,maxlon,maxlat（逗号分隔，EPSG:4326）"},
                    "date_from": {"type": "string", "description": "开始日期 YYYY-MM-DD，可选"},
                    "date_to": {"type": "string", "description": "结束日期 YYYY-MM-DD，可选"},
                    "cloud_max": {"type": "number", "description": "云量上限 0~100，可选"},
                    "limit": {"type": "integer", "description": "返回条数，默认 5，最大 100"},
                },
                "required": ["bbox"],
            },
            allowed_agents=self.allowed_agents,
        )

    def run(self, args, ctx):
        bbox = _coerce_bbox_arg(args.get("bbox"))
        if bbox is None:
            return {"error": "bbox 格式错误，需要 minlon,minlat,maxlon,maxlat"}
        try:
            from apps.services.catalog.services import search_catalog
            items = search_catalog(
                bbox,
                date_from=_parse_date_arg(args.get("date_from")),
                date_to=_parse_date_arg(args.get("date_to")),
                cloud_max=_coerce_cloud_max(args.get("cloud_max")),
                limit=args.get("limit") or 5,
            )
        except Exception:  # noqa: BLE001 —— 工具调用容错，返回 error 由 LLM 修正
            logger.warning("search_catalog 工具执行异常", exc_info=True)
            return {"error": "影像目录检索失败"}
        return {"items": items}


class DispatchImageTool(Tool):
    """把影像目录中选定的一条影像派发到遥感算法工作流执行。"""

    name = "dispatch_image"
    allowed_agents = ("llm_param",)

    def __init__(self, modules):
        # modules: MODULES 目录；只需 key 列表做枚举与校验
        self._module_keys = [m["key"] for m in (modules or [])]
        super().__init__(
            name=self.name,
            description="把影像目录中选定的一条影像派发到遥感算法工作流执行（按模块所需参数运行算法），返回 task_id",
            parameters={
                "type": "object",
                "properties": {
                    "image_id": {"type": "integer", "description": "影像目录记录 id（来自 search_catalog 返回的 image_id）"},
                    "module": {"type": "string", "enum": self._module_keys, "description": "算法模块 key"},
                    "params": {"type": "object", "description": "该模块的请求参数对象（模块专属字段，参照 extract_params 的 schema）"},
                },
                "required": ["image_id", "module"],
            },
            allowed_agents=self.allowed_agents,
        )

    def run(self, args, ctx):
        image_id = args.get("image_id")
        module = args.get("module")
        params = args.get("params") if isinstance(args.get("params"), dict) else {}
        if not isinstance(image_id, int) or isinstance(image_id, bool):
            return {"error": "image_id 必须为整数"}
        if module not in self._module_keys:
            return {"error": f"未知模块 {module}"}
        # 参数校验在 agent 层完成（services 层不反向依赖 agent 校验器，§架构单向依赖）
        from ..agents.llm_param.validate import validate_params

        errors = validate_params(module, params)
        if errors:
            return {"errors": errors}
        from apps.services.catalog.services import dispatch_to_workflow
        return dispatch_to_workflow(image_id, module, params)
