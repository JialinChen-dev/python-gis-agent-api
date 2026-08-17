"""替代影像推荐：从影像目录数据库（PostGIS）检索，不做在线检索 API。

空目录/无匹配/异常 → degraded 空列表（不报错），由 precheck.py 转「询问用户是否降级」。
与 apps.services.catalog.services.search_catalog 解耦：本模块只负责组装响应结构，检索逻辑在 imagery。
"""
import logging

from apps.services.catalog.services import search_catalog

logger = logging.getLogger(__name__)


def available() -> bool:
    """影像目录为本地库，无外部 key 依赖，恒可用。"""
    return True


def recommend_alternative(bbox_4326, *, cloud_threshold=None, limit=5) -> dict:
    """按 bbox 从影像目录检索替代影像。任何失败降级为空列表（degraded=True + note），绝不抛。

    返回 {provider:"catalog", configured, degraded, note, items:[image 记录 dict]}。
    items 含 image_id / bounds_4326 / footprint，供 LLM/前端选定后 dispatch_image 派发。
    """
    if not bbox_4326 or len(bbox_4326) != 4:
        return _empty("缺少地理范围，无法检索替代影像")
    try:
        items = search_catalog(bbox_4326, cloud_max=cloud_threshold, limit=limit)
    except Exception:  # noqa: BLE001 —— 异常仅记日志，note 用固定文案避免泄露内部细节
        logger.exception("影像目录检索异常")
        return _empty("影像目录检索调用失败，已降级")
    return {
        "provider": "catalog",
        "configured": True,
        "degraded": not items,  # 无匹配 → 降级（由 precheck 转 recommend_unavailable 询问用户）
        "note": "" if items else "影像目录中未检索到同区域可用影像",
        "items": items,
    }


def _empty(note: str, *, degraded: bool = True) -> dict:
    return {"provider": "catalog", "configured": True, "degraded": degraded, "note": note, "items": []}
