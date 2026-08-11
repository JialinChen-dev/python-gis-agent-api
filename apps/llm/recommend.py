"""天地图替代影像推荐适配器（阶段零 P0_Reject）。

可插拔：`TIANDITU_API_KEY` / `TIANDITU_IMAGE_SEARCH_URL` 未配置或调用失败 →
返回 degraded 空列表（不报错），由 precheck.py 转「询问用户是否降级」。
真实端点字段名以 `TIANDITU_IMAGE_SEARCH_URL` 联调为准，本模块做防御式解析。
"""
import logging

import requests
from django.conf import settings

logger = logging.getLogger(__name__)


def available() -> bool:
    """天地图适配器是否已配置可用（key + 检索 URL 均非空）。"""
    return bool(settings.TIANDITU_API_KEY and settings.TIANDITU_IMAGE_SEARCH_URL)


def recommend_alternative(bbox_4326, *, sensor_hint=None, cloud_threshold=None, limit=5) -> dict:
    """按 bbox 检索替代影像。任何失败降级为空列表（degraded=True + note），绝不抛。

    返回 {provider, configured, degraded, note, items:[{sensor,date,cloud_cover,source,thumbnail_url,download_url}]}。
    """
    if not settings.TIANDITU_API_KEY:
        return _empty("未配置 TIANDITU_API_KEY，已跳过替代影像推荐", configured=False)
    if not settings.TIANDITU_IMAGE_SEARCH_URL:
        return _empty("未配置 TIANDITU_IMAGE_SEARCH_URL，已跳过替代影像推荐", configured=False)
    if not bbox_4326 or len(bbox_4326) != 4:
        return _empty("缺少地理范围，无法检索替代影像")

    params = {
        "key": settings.TIANDITU_API_KEY,
        "bbox": ",".join(str(x) for x in bbox_4326),
        "count": limit,
    }
    if cloud_threshold is not None:
        params["cloud"] = cloud_threshold
    try:
        payload = _fetch(settings.TIANDITU_IMAGE_SEARCH_URL, params)
    except (requests.RequestException, ValueError) as exc:
        logger.warning("天地图检索调用失败：%s", exc)
        return _empty("天地图检索调用失败，已降级")
    items = _normalize_items(payload, limit)
    return {
        "provider": "tianditu",
        "configured": True,
        "degraded": False,
        "note": "" if items else "未检索到替代影像",
        "items": items,
    }


def _fetch(url, params, timeout=None):
    """GET 请求并解析 JSON；非 200 / JSON 解析失败抛异常由调用方降级。"""
    resp = requests.get(url, params=params, timeout=timeout or settings.TIANDITU_TIMEOUT)
    if resp.status_code >= 400:
        raise requests.HTTPError(f"HTTP {resp.status_code}")
    return resp.json()


def _normalize_items(payload, limit):
    """防御式归一化：接受顶层 list 或含 data/result/items/rows 键的 dict；异常返回 []。"""
    if isinstance(payload, list):
        raw = payload
    elif isinstance(payload, dict):
        raw = None
        for key in ("data", "result", "items", "rows"):
            if isinstance(payload.get(key), list):
                raw = payload[key]
                break
        if raw is None:
            return []
    else:
        return []
    items = []
    for it in raw[:limit]:
        if not isinstance(it, dict):
            continue
        items.append({
            "sensor": _first(it, ("sensor", "satellite", "satelliteName"), "未知"),
            "date": _first(it, ("date", "time", "acquisitionDate", "imagingDate"), ""),
            "cloud_cover": _to_float(_first(it, ("cloud_cover", "cloudCover", "cloudPercent"), None)),
            "source": "天地图",
            "thumbnail_url": _first(it, ("thumbnail_url", "thumbnail", "thumbnailUrl"), ""),
            "download_url": _first(it, ("download_url", "download", "downloadUrl", "url"), ""),
        })
    return items


def _empty(note, *, degraded=True, configured=None):
    if configured is None:
        configured = available()
    return {
        "provider": "tianditu",
        "configured": configured,
        "degraded": bool(degraded),
        "note": note,
        "items": [],
    }


def _first(d, keys, default=None):
    for k in keys:
        v = d.get(k)
        if v not in (None, ""):
            return v
    return default


def _to_float(value):
    if value in (None, ""):
        return None
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return None
