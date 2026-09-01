"""影像目录服务：检索（search_catalog）与派发（dispatch_to_workflow）。

供 precheck 的替代影像推荐与 LLM 工具（search_catalog / dispatch_image）共用。
本模块只依赖 foundation 层（单向依赖：api → agent → services → foundation）：
参数校验由调用方（agent 层 dispatch_image 工具）完成；任务创建统一走
foundation.tasks.task_factory.create_task_and_enqueue（优先模块自有任务，正确
处理 clip_connectfunc 等非统一 run() 签名，不走硬编码通用执行器）。
"""
import json
import logging

from django.contrib.gis.geos import Polygon

logger = logging.getLogger(__name__)

_DEFAULT_LIMIT = 5
_MAX_LIMIT = 100


def search_catalog(bbox_4326, *, date_from=None, date_to=None, cloud_max=None, limit=_DEFAULT_LIMIT):
    """按 bbox 相交 + 日期范围 + 云量过滤检索影像目录（status=available）。

    bbox_4326: [minlon, minlat, maxlon, maxlat]（EPSG:4326）。
    返回 [{image_id, filename, sensor, product_type, date, cloud_cover,
          bounds_4326, footprint(geojson dict)}] —— 不含 file_path（防服务器路径泄露）。
    无匹配/bbox 缺失/空库 → []（调用方降级询问用户）。
    """
    from .models import ImageRecord

    # bbox 缺失或非法 → 无匹配，直接返回 []（绝不回退为全表返回）
    poly, bbox_ok = _bbox_to_polygon(bbox_4326)
    if not bbox_ok:
        return []

    qs = ImageRecord.objects.filter(status="available")
    if poly is not None:
        qs = qs.filter(footprint__intersects=poly)
    if date_from:
        qs = qs.filter(acquisition_date__gte=date_from)
    if date_to:
        qs = qs.filter(acquisition_date__lte=date_to)
    if cloud_max is not None:
        qs = qs.filter(cloud_cover__lte=cloud_max)
    qs = qs.order_by("-acquisition_date", "cloud_cover")[: _clamp_limit(limit)]
    return [_record_to_dict(r) for r in qs]


def dispatch_to_workflow(image_id, module, params):
    """把库中影像派发到算法工作流：创建 TaskResult → 入队（模块任务优先）。

    返回 {task_id, status}；记录不存在/状态不可用/未知模块/入队失败返回 {error}。
    本函数不抛异常。参数校验（validate_params）由调用方（agent 层 dispatch_image
    工具）在派发前完成——services 层不反向依赖 agent 校验器。

    注意：params 中的 bbox 会被影像自身 bounds_4326 **覆盖**（语义=处理该影像全范围，
    与 process 流程 _resolve_effective_bbox 一致）；如需子区域处理，先裁剪影像再入库。
    """
    from .models import ImageRecord
    from importlib import import_module

    from apps.foundation.tasks.task_factory import create_task_and_enqueue

    try:
        rec = ImageRecord.objects.get(pk=image_id, status="available")
    except ImageRecord.DoesNotExist:
        return {"error": f"影像目录中不存在可用的 image_id={image_id}"}

    # 模块有效性：services 层可判（存在 <module>_task 模块任务），无需反向依赖 agent
    try:
        tasks_mod = import_module(f"apps.services.{module}.tasks")
    except ImportError:
        return {"error": f"未知模块 {module}"}
    if not hasattr(tasks_mod, f"{module}_task"):
        return {"error": f"未知模块 {module}"}

    final_params = dict(params or {})
    bounds = rec.bounds_4326
    if bounds:
        final_params["bbox"] = bounds  # 与 process 流程 _resolve_effective_bbox 一致

    try:
        task_id = create_task_and_enqueue(
            module_name=module,
            params=final_params,
            input_files=[rec.file_path],
        )
    except Exception as exc:  # noqa: BLE001 —— 派发失败（含入队失败）转错误返回，不抛
        logger.warning("dispatch_to_workflow 派发失败（image_id=%s, module=%s）: %s",
                       image_id, module, exc)
        return {"error": f"影像派发失败：{exc}"}
    return {"task_id": task_id, "status": "pending"}


def _record_to_dict(rec):
    return {
        "image_id": rec.pk,
        "filename": rec.filename,
        "sensor": rec.sensor,
        "product_type": rec.product_type,
        "date": rec.acquisition_date.isoformat() if rec.acquisition_date else None,
        "cloud_cover": rec.cloud_cover,
        "bounds_4326": rec.bounds_4326,
        "footprint": _footprint_geojson(rec.footprint),
    }


def _footprint_geojson(footprint):
    """GEOS geometry → GeoJSON dict；None/异常返回 None。

    GEOS 的 .json 返回 GeoJSON 字符串，需 json.loads 成 dict（否则被二次编码）。
    """
    if footprint is None:
        return None
    try:
        return json.loads(footprint.json)
    except (TypeError, ValueError, KeyError):
        return None


def _bbox_to_polygon(bbox_4326):
    """[minlon,minlat,maxlon,maxlat] → (Polygon(4326), ok)。

    ok=False：bbox 缺失或非法（缺失/长度≠4/非数值/退化 min≥max 一律视为无匹配，
    调用方应返回 []，绝不回退为全表）；ok=True 时 poly 必为合法矩形。
    """
    if not bbox_4326 or len(bbox_4326) != 4:
        return None, False
    try:
        w, s, e, n = [float(x) for x in bbox_4326]
    except (TypeError, ValueError):
        return None, False
    if w >= e or s >= n:
        return None, False
    return Polygon.from_bbox((w, s, e, n)), True


def _clamp_limit(limit):
    try:
        n = max(1, min(int(limit), _MAX_LIMIT))
    except (TypeError, ValueError):
        return _DEFAULT_LIMIT
    return n
