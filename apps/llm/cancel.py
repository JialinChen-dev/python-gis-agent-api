"""对话取消令牌（Redis 实现，跨 worker 一致）。

前端点击「停止」后调用 POST /api/v1/llm/cancel 写入取消标记；正在执行的
parse/精修链路通过 cancel_check 回调轮询该标记，命中即抛 LlmCancelled
中断当前 LLM 请求，避免「前端断开连接、后端线程继续跑完整个工具循环」。

Redis 不可用时全部优雅降级（check 恒 False），绝不阻断主链路
（test_settings 无 Redis 时测试同样不受影响）。
"""
import logging

from django.conf import settings

logger = logging.getLogger(__name__)

_CANCEL_TTL_SECONDS = 60


def _redis():
    import redis as redis_lib

    return redis_lib.Redis.from_url(
        settings.CELERY_BROKER_URL, protocol=2,
        socket_connect_timeout=1, socket_timeout=1, health_check_interval=0,
    )


def _key(conversation_id) -> str:
    return f"llm:cancel:{conversation_id}"


def mark(conversation_id) -> bool:
    """写入取消标记，返回是否成功（Redis 不可用时 False）。"""
    if conversation_id is None:
        return False
    try:
        r = _redis()
        try:
            r.setex(_key(conversation_id), _CANCEL_TTL_SECONDS, "1")
            return True
        finally:
            r.close()
    except Exception:  # noqa: BLE001 —— 取消标记失败不影响主链路
        logger.warning("取消标记写入失败（降级：无法取消该轮对话）")
        return False


def check(conversation_id) -> bool:
    """查询取消标记；Redis 不可用 / 无标记返回 False。"""
    if conversation_id is None:
        return False
    try:
        r = _redis()
        try:
            return r.get(_key(conversation_id)) is not None
        finally:
            r.close()
    except Exception:  # noqa: BLE001 —— 取消查询失败视为未取消
        return False


def clear(conversation_id):
    """请求开始前清理历史标记，避免上一轮遗留影响本轮。"""
    if conversation_id is None:
        return
    try:
        r = _redis()
        try:
            r.delete(_key(conversation_id))
        finally:
            r.close()
    except Exception:  # noqa: BLE001
        pass
