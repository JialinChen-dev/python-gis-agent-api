"""对话取消令牌（Redis 实现，跨 worker 一致）。

前端点击「停止」后调用 POST /api/v1/llm/cancel 写入取消标记；正在执行的
parse/精修链路通过 cancel_check 回调轮询该标记，命中即抛 LlmCancelled
中断当前 LLM 请求，避免「前端断开连接、后端线程继续跑完整个工具循环」。

Redis key 带 agent 前缀（`llm:cancel:{agent}:{id}`），防跨 agent 误取消
（多智能体分离后 param/vector 会话各自独立取消）。

scope（plan §8.5 执行循环停止语义）：
- "round"（默认）：停本轮，命中即中断当前 LLM 请求；
- "loop"：停执行循环，已完成子 agent 结果保留、未执行的不再委派。
  key 用 `llm:cancel:loop:{agent}:{id}` 与 round 分开，check 两个都查。

Redis 不可用时全部优雅降级（check 恒 False），绝不阻断主链路
（test_settings 无 Redis 时测试同样不受影响）。

位置：`apps.agent.util`（通用状态令牌基础设施，多 agent 共用）。
"""
import logging

from django.conf import settings

logger = logging.getLogger(__name__)

_CANCEL_TTL_SECONDS = 60
_DEFAULT_AGENT = "llm_param"


def _redis():
    import redis as redis_lib

    return redis_lib.Redis.from_url(
        settings.CELERY_BROKER_URL, protocol=2,
        socket_connect_timeout=1, socket_timeout=1, health_check_interval=0,
    )


def _key(conversation_id, agent=_DEFAULT_AGENT, scope="round") -> str:
    prefix = "llm:cancel:loop" if scope == "loop" else "llm:cancel"
    return f"{prefix}:{agent}:{conversation_id}"


def mark(conversation_id, agent=_DEFAULT_AGENT, scope="round") -> bool:
    """写入取消标记，返回是否成功（Redis 不可用时 False）。"""
    if conversation_id is None:
        return False
    try:
        r = _redis()
        try:
            r.setex(_key(conversation_id, agent, scope), _CANCEL_TTL_SECONDS, "1")
            return True
        finally:
            r.close()
    except Exception:  # noqa: BLE001 —— 取消标记失败不影响主链路
        logger.warning("取消标记写入失败（降级：无法取消该轮对话）")
        return False


def check(conversation_id, agent=_DEFAULT_AGENT) -> bool:
    """查询取消标记（round + loop 任一命中即 True）；Redis 不可用 / 无标记返回 False。"""
    if conversation_id is None:
        return False
    try:
        r = _redis()
        try:
            return (
                r.get(_key(conversation_id, agent, "round")) is not None
                or r.get(_key(conversation_id, agent, "loop")) is not None
            )
        finally:
            r.close()
    except Exception:  # noqa: BLE001 —— 取消查询失败视为未取消
        return False


def check_scope(conversation_id, agent=_DEFAULT_AGENT, scope="round") -> bool:
    """按 scope 单独查询取消标记；Redis 不可用 / 无标记返回 False。"""
    if conversation_id is None:
        return False
    try:
        r = _redis()
        try:
            return r.get(_key(conversation_id, agent, scope)) is not None
        finally:
            r.close()
    except Exception:  # noqa: BLE001
        return False


def clear(conversation_id, agent=_DEFAULT_AGENT, scope=None):
    """请求开始前清理历史标记，避免上一轮遗留影响本轮。

    scope 为 None 时同时清理 round + loop 两个标记。
    """
    if conversation_id is None:
        return
    keys = [_key(conversation_id, agent, "round"), _key(conversation_id, agent, "loop")]
    if scope:
        keys = [_key(conversation_id, agent, scope)]
    try:
        r = _redis()
        try:
            r.delete(*keys)
        finally:
            r.close()
    except Exception:  # noqa: BLE001
        pass
