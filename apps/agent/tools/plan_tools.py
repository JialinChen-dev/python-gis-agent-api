"""planner agent 专用工具集（plan §9.4）：感知 + 执行，仅 planner 可装配。

- `inspect_metadata`：读 TIF 元数据（复用 foundation.geo.tiff_meta.read_tif_metadata）；
- `calc_histogram`：影像直方图统计（foundation.geo.histogram.calc_histogram，降采样 ~1s）；
- `list_historical_tasks`：查同模块历史任务参数（TaskResult，MySQL），供规则/LLM 推断
  min_polygon/algo 等参数分布（众数统计在 planner 侧 rules.py 完成，本工具保持机械执行）；
- `execute_algorithm`：**execute 权限，仅 planner**——创建 TaskResult + 复制 TIF + bbox
  规整 + 入队 `execute_algorithm`（复用 foundation.tasks.task_factory.create_task_and_enqueue，
  与 process 端点同公共函数）。plan_params 白名单过滤由 planner agent 侧完成（依赖
  agents/planner/rules.py，本文件禁止反向依赖 agents/，故不在此校验白名单）。

分层规则（plan §2）：`tools/` 可调 `util/`、`apps/foundation/`，禁止反向依赖 `agents/`。
tif_path 等敏感路径一律从 ctx 取（LLM 不需知道服务器路径）。
"""
import logging

from django.conf import settings

from apps.foundation.geo.histogram import calc_histogram
from apps.foundation.geo.tiff_meta import read_tif_metadata

from .base import Tool

logger = logging.getLogger(__name__)


def _ctx_tif_path(ctx):
    """取上下文中的 TIF 路径（LLM 不传路径，由执行上下文注入）。"""
    return (ctx or {}).get("tif_path") or None


def _ctx_tif_paths(ctx):
    """取上下文中的全量 TIF 路径列表（双时相/多时相；vlm/planner 用首张主影像，任务收全量）。"""
    paths = (ctx or {}).get("tif_paths") or []
    return [str(p) for p in paths if p]


def _ctx_module(ctx):
    """取上下文中的模块 key。"""
    return (ctx or {}).get("module") or None


class InspectMetadataTool(Tool):
    """读 TIF 元数据（SENSOR/日期/太阳天顶角/波段数/范围），供 planner 感知影像。"""

    name = "inspect_metadata"
    allowed_agents = ("planner",)

    def __init__(self):
        super().__init__(
            name=self.name,
            description=(
                "读取当前 TIF 影像的元数据：传感器/采集日期/太阳天顶角/波段数/"
                "地理范围/波段映射等，供参数规划决策参考。"
            ),
            parameters={
                "type": "object",
                "properties": {},
                "required": [],
            },
            allowed_agents=self.allowed_agents,
        )

    def run(self, args, ctx):
        tif_path = _ctx_tif_path(ctx)
        if not tif_path:
            return {"error": "当前没有可感知的 TIF 影像（未上传或已清理）"}
        meta = read_tif_metadata(str(tif_path))
        if meta is None:
            return {"error": "无法读取影像元数据"}
        # 只透出规划相关字段（防服务器路径/敏感 tag 外泄）
        return {
            "filename": meta.get("filename"),
            "width": meta.get("width"),
            "height": meta.get("height"),
            "count": meta.get("count"),
            "dtype": meta.get("dtype"),
            "crs": meta.get("crs"),
            "bounds_4326": meta.get("bounds_4326"),
            "sensor": meta.get("sensor"),
            "solar_zenith": meta.get("solar_zenith"),
            "tags": meta.get("tags") or {},
        }


class CalcHistogramTool(Tool):
    """影像直方图统计（浑浊度分布线索，水域破碎度推断用，~1s 内）。"""

    name = "calc_histogram"
    allowed_agents = ("planner",)

    def __init__(self):
        super().__init__(
            name=self.name,
            description=(
                "对当前 TIF 影像做降采样直方图统计（各波段 min/max/mean/std/分布），"
                "用于推断水体浑浊度分布与水系破碎度（均质 vs 破碎），辅助 min_polygon 等参数决策。"
            ),
            parameters={
                "type": "object",
                "properties": {},
                "required": [],
            },
            allowed_agents=self.allowed_agents,
        )

    def run(self, args, ctx):
        tif_path = _ctx_tif_path(ctx)
        if not tif_path:
            return {"error": "当前没有可感知的 TIF 影像（未上传或已清理）"}
        result = calc_histogram(str(tif_path))
        if result is None:
            return {"error": "无法计算影像直方图"}
        return result


class CalcImageQualityTool(Tool):
    """影像质量粗评（云量/条带/有效像元，plan §9.4 一图一策）。

    启发式（降采样像素亮度/白度→云、行均值突变→条带、无效像元占比），
    用于触发「质量异常升级 LLM」（云量>20% 或有效像元<60%）。
    """

    name = "calc_image_quality"
    allowed_agents = ("planner",)

    def __init__(self):
        super().__init__(
            name=self.name,
            description=(
                "评估当前影像质量：云量占比（亮白像元启发）、条带占比（行均值突变）、"
                "有效像元/无数据占比与质量分（0~100）。云量高或有效像元少时算法结果"
                "可能失真，规划应考虑降级策略。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "metric": {
                        "type": "string",
                        "enum": ["cloud", "stripe", "valid_pixel", "all"],
                        "description": "关注的指标（缺省 all=全部）",
                    },
                },
                "required": [],
            },
            allowed_agents=self.allowed_agents,
        )

    def run(self, args, ctx):
        from apps.foundation.geo.image_stats import calc_quality

        tif_path = _ctx_tif_path(ctx)
        if not tif_path:
            return {"error": "当前没有可感知的 TIF 影像（未上传或已清理）"}
        metric = str(args.get("metric") or "all").lower()
        if metric not in ("cloud", "stripe", "valid_pixel", "all"):
            metric = "all"
        try:
            result = calc_quality(str(tif_path), metric=metric)
        except Exception as exc:  # noqa: BLE001 —— 感知失败降级，绝不阻断
            logger.warning("calc_image_quality 失败: %s", exc, exc_info=True)
            return {"error": f"影像质量评估失败：{exc}"}
        if result is None:
            return {"error": "无法计算影像质量指标"}
        return result


class CalcRegionStatsTool(Tool):
    """区域统计（参照矢量面优先，plan §9.4 一图一策）。

    区域内逐波段 mean/std/min/max/百分位/直方图，供规划仲裁参照面区域的地物量级
    （如水体宽度/植被密度异质度 → min_polygon/algo/波段）；参照面 >20 个回落 bbox 包络。
    """

    name = "calc_region_stats"
    allowed_agents = ("planner",)

    def __init__(self):
        super().__init__(
            name=self.name,
            description=(
                "统计影像指定区域（参照矢量面 GeoJSON 或 bbox）内的逐波段分布："
                "均值/标准差/最值/百分位/直方图，并给出区域占全片比例。参照面优先，"
                "面数过多或只给 bbox 时按 bbox 包络统计。用于了解目标区域地物量级。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "refine_geojson": {
                        "type": "object",
                        "description": "参照/精修矢量面 GeoJSON（FeatureCollection/Feature/几何），"
                                       "缺省用上下文已确认区域",
                    },
                    "bbox": {
                        "type": "array",
                        "items": {"type": "number"},
                        "description": "可选 bbox [minlon, minlat, maxlon, maxlat]，"
                                       "无参照面时按此统计",
                    },
                    "bands": {
                        "type": "array",
                        "items": {"type": "integer"},
                        "description": "可选 1-based 波段号列表，缺省统计前若干波段",
                    },
                },
                "required": [],
            },
            allowed_agents=self.allowed_agents,
        )

    def run(self, args, ctx):
        from apps.foundation.geo.image_stats import calc_region_stats

        tif_path = _ctx_tif_path(ctx)
        if not tif_path:
            return {"error": "当前没有可感知的 TIF 影像（未上传或已清理）"}
        bbox = args.get("bbox")
        if bbox is not None and (not isinstance(bbox, (list, tuple)) or len(bbox) != 4):
            return {"error": "bbox 须为 [minlon, minlat, maxlon, maxlat]"}
        refine_geojson = (args.get("refine_geojson")
                          or ctx.get("refine_geojson") or None)
        bands = args.get("bands")
        try:
            result = calc_region_stats(
                str(tif_path), bbox_4326=bbox, refine_geojson=refine_geojson,
                bands=bands,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("calc_region_stats 失败: %s", exc, exc_info=True)
            return {"error": f"区域统计失败：{exc}"}
        if result is None:
            return {"error": "无法计算区域统计（缺波段/裁剪失败/无有效像素）"}
        return result


class CalcFluxIndexTool(Tool):
    """光谱指数分布（NDVI/NDWI/MNDWI/EVI，plan §9.4 一图一策）。

    指数分布 mean/std/分位/直方图，供规划判断地物活度/水体强度（如 vgt_des 植被
    指数 → minimum 阈值；water_auto 水体指数 → 连通口径）。
    """

    name = "calc_flux_index"
    allowed_agents = ("planner",)

    def __init__(self):
        super().__init__(
            name=self.name,
            description=(
                "计算影像光谱指数（NDVI/NDWI/MNDWI/EVI）的分布统计：均值/标准差/"
                "最值/百分位/直方图与有效像素占比，可选按 bbox 统计。波段号可用参数"
                "显式指定，缺省按传感器自动推断近红外/红/绿/蓝/短波红外。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "index_type": {
                        "type": "string",
                        "enum": ["NDVI", "NDWI", "MNDWI", "EVI"],
                        "description": "指数类型，缺省 NDVI",
                    },
                    "red_band": {"type": "integer", "description": "红波段 1-based 号（缺省自动推断）"},
                    "green_band": {"type": "integer", "description": "绿波段 1-based 号（缺省自动推断）"},
                    "nir_band": {"type": "integer", "description": "近红外 1-based 号（缺省自动推断）"},
                    "blue_band": {"type": "integer", "description": "蓝波段 1-based 号（EVI 需要）"},
                    "swir_band": {"type": "integer", "description": "短波红外 1-based 号（MNDWI 需要）"},
                    "bbox": {
                        "type": "array",
                        "items": {"type": "number"},
                        "description": "可选 bbox [minlon, minlat, maxlon, maxlat]",
                    },
                },
                "required": [],
            },
            allowed_agents=self.allowed_agents,
        )

    def run(self, args, ctx):
        from apps.foundation.geo.image_stats import calc_flux_index

        tif_path = _ctx_tif_path(ctx)
        if not tif_path:
            return {"error": "当前没有可感知的 TIF 影像（未上传或已清理）"}
        bbox = args.get("bbox")
        if bbox is not None and (not isinstance(bbox, (list, tuple)) or len(bbox) != 4):
            return {"error": "bbox 须为 [minlon, minlat, maxlon, maxlat]"}
        try:
            result = calc_flux_index(
                str(tif_path), index_type=args.get("index_type") or "NDVI",
                bbox_4326=bbox,
                red_band=args.get("red_band"), green_band=args.get("green_band"),
                nir_band=args.get("nir_band"), blue_band=args.get("blue_band"),
                swir_band=args.get("swir_band"),
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("calc_flux_index 失败: %s", exc, exc_info=True)
            return {"error": f"指数计算失败：{exc}"}
        if result is None:
            return {"error": "无法计算光谱指数（缺必要波段或裁剪失败）"}
        return result


class ListHistoricalTasksTool(Tool):
    """查同模块历史任务参数（TaskResult，MySQL），供规则/LLM 推断参数分布。

    **质量过滤（P2，plan §11.1）**：只统计 REVIEWED/SUCCESS 且审核通过的任务参数
    （review_data.verdict 非 rejected/not_meet/pending_review）；FAILED/REJECTED/
    PENDING_REVIEW 排除——坏结果不污染规划（垃圾进垃圾出）。可选按区域细分
    （province/area_name，不同区域水文差异大，跨区域众数无意义）。
    """

    name = "list_historical_tasks"
    allowed_agents = ("planner",)

    def __init__(self):
        super().__init__(
            name=self.name,
            description=(
                "查询本模块最近的历史任务参数（仅审核通过/成功的任务，坏结果已剔除），"
                "含 min_polygon/algo 等可规划字段，用于统计常见取值（众数）作为参数规划"
                "参考。返回最近 N 条任务的参数列表。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "module": {
                        "type": "string",
                        "description": "算法模块 key（缺省取当前上下文模块）",
                    },
                    "limit": {
                        "type": "integer",
                        "description": "返回条数，默认 10，最大 50",
                    },
                    "province": {
                        "type": "string",
                        "description": "可选：按省份过滤（区域细分，跨区域众数无意义）",
                    },
                    "area_name": {
                        "type": "string",
                        "description": "可选：按区域名过滤",
                    },
                },
                "required": [],
            },
            allowed_agents=self.allowed_agents,
        )

    def run(self, args, ctx):
        from apps.foundation.models import TaskResult

        module = args.get("module") or _ctx_module(ctx)
        if not module:
            return {"error": "未指定模块，无法查询历史任务"}
        limit = args.get("limit") or 10
        try:
            limit = max(1, min(int(limit), 50))
        except (TypeError, ValueError):
            limit = 10

        try:
            qs = TaskResult.objects.filter(
                module=module,
                status__in=[TaskResult.Status.SUCCESS, TaskResult.Status.REVIEWED],
            ).order_by("-id")
            # 区域细分（P2）：按省份过滤（区域字段名模块各异，v1 仅省份，JSON 查询
            # 不受支持时忽略该过滤，绝不阻断）
            province = (args.get("province") or ctx.get("province") or "").strip() or None
            if province:
                try:
                    qs = qs.filter(params__province=province)
                except Exception:  # noqa: BLE001
                    pass
            # 抓取多取 4 倍再在 Python 侧做审核质量过滤（DB 无关、健壮）
            rows = list(qs[: limit * 4].values("params", "review_data"))
            bad_verdicts = {"rejected", "not_meet", "pending_review"}
            recent = [
                r["params"] for r in rows
                if isinstance(r["params"], dict)
                and (r["review_data"] or {}).get("verdict") not in bad_verdicts
            ][:limit]
        except Exception:  # noqa: BLE001 —— 历史查询失败不阻断规划
            logger.warning("list_historical_tasks 查询失败（模块 %s）", module, exc_info=True)
            return {"error": "历史任务查询失败（数据库暂不可用）"}
        return {
            "module": module,
            "count": len(recent),
            "recent_params": recent,
        }


class ExecuteAlgorithmTool(Tool):
    """把规划参数注入请求体，创建算法任务并入队执行（execute 权限，Lead 直属，plan §12.4）。

    定义保留在本文件（工具实现与感知层无关）：`allowed_agents=("lead",)`，由 lead 装配
    注册（§12.4 「execute_algorithm 从 planner 收归 Lead 直属」）；planner 只保留规划职责，
    不再持有 execute 工具。
    """

    name = "execute_algorithm"
    allowed_agents = ("lead",)

    def __init__(self):
        super().__init__(
            name=self.name,
            description=(
                "把（已合并的）算法请求参数创建为后台任务执行：复制输入 TIF 落盘、"
                "规整 bbox、入队算法任务，返回 task_id。执行记录进 agent_trace/stage_log。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "module": {
                        "type": "string",
                        "description": "算法模块 key",
                    },
                    "params": {
                        "type": "object",
                        "description": "算法请求参数（含规划值与 LLM 提取值合并后的完整参数）",
                    },
                },
                "required": ["module", "params"],
            },
            allowed_agents=self.allowed_agents,
        )

    def run(self, args, ctx):
        from apps.foundation.tasks.task_factory import create_task_and_enqueue

        module = args.get("module") or _ctx_module(ctx)
        params = args.get("params") if isinstance(args.get("params"), dict) else {}
        tif_path = _ctx_tif_path(ctx)
        tif_paths = _ctx_tif_paths(ctx) or ([str(tif_path)] if tif_path else [])
        if not module:
            return {"error": "未指定模块，无法执行算法"}
        # 无输入影像（精修开关关闭/恢复条目无 raw File）：拒绝执行并提示，绝不空跑
        if not tif_paths:
            return {"error": "缺少输入影像（TIF），无法执行算法，请先上传影像"}
        try:
            # Lead 直属归类：ctx 带 _lead_owned → 任务标记为 Lead 编排自有，后台 review
            # 信号对其跳过 auto_rerun（由可见的 lead_review_loop 单点审核，防双通知路径）。
            extra = {"_lead_owned": True} if ctx.get("_lead_owned") else None
            task_id = create_task_and_enqueue(
                module_name=module,
                params=params,
                input_files=tif_paths,
                file_refs=None,
                extra_result_data=extra,
            )
        except Exception as exc:  # noqa: BLE001 —— 建任务失败返回 error，由 Lead 统一回复
            logger.warning("execute_algorithm 建任务失败（模块 %s）: %s", module, exc, exc_info=True)
            return {"error": f"创建算法任务失败：{exc}"}
        return {"task_id": task_id, "status": "pending", "module": module}
