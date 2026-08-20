"""待确认流水线计划暂存（R1 §1.1）：Lead 计划先行确认门的状态锚点。

与 planner `_save_plan_state` / confirm / execstate 同质：Redis 为主、进程内存降级，
key `llm:plan_pending:{conversation_id}`，TTL=`AGENT_PLAN_TTL`（默认 300s，与
AGENT_CONFIRM_TIMEOUT 同风格）。

语义：`_try_workflow` 判定匹配固定流水线时，**先不启动**，登记待确认计划；
用户批准（approved_workflow）→ 清空并启动；用户修改 → 覆盖为修订后计划（仍待确认）。
跨 worker 一致（SSE / parse 长连接与 confirm 上行落在不同 gunicorn worker）。
"""
import json
import logging
import time

from django.conf import settings

logger = logging.getLogger(__name__)

# Redis 不可用降级：进程内存字典（单 worker 可用，多 worker 下修订可能跨实例丢失）
_MEM_PENDING: dict = {}


def _redis():
    import redis as redis_lib

    return redis_lib.Redis.from_url(
        settings.CELERY_BROKER_URL, protocol=2,
        socket_connect_timeout=1, socket_timeout=1, health_check_interval=0,
    )


def _ttl() -> int:
    return int(getattr(settings, "AGENT_PLAN_TTL", 300) or 300)


def save_pending_plan(conversation_id, plan) -> None:
    """登记/覆盖待确认计划（plan 为 {workflow_id, inputs, plan, steps, ...}）。"""
    if not conversation_id:
        return
    payload = {
        "workflow_id": (plan or {}).get("workflow_id"),
        "inputs": dict((plan or {}).get("inputs") or {}),
        "plan": (plan or {}).get("plan") or "",
        "steps": list((plan or {}).get("steps") or []),
        "revised_at": time.time(),
    }
    try:
        r = _redis()
        try:
            r.setex(
                f"llm:plan_pending:{conversation_id}", _ttl(),
                json.dumps(payload, ensure_ascii=False),
            )
        finally:
            r.close()
    except Exception:  # noqa: BLE001 —— 降级内存，不阻断
        logger.warning("待确认计划写入 Redis 失败（降级进程内存）")
        _MEM_PENDING[conversation_id] = payload


def load_pending_plan(conversation_id):
    """读待确认计划；无会话/已过期返回 None。"""
    if not conversation_id:
        return None
    try:
        r = _redis()
        try:
            raw = r.get(f"llm:plan_pending:{conversation_id}")
            return json.loads(raw) if raw else None
        finally:
            r.close()
    except Exception:  # noqa: BLE001
        return _MEM_PENDING.get(conversation_id)


def clear_pending_plan(conversation_id) -> None:
    """清空待确认计划（批准启动 / 放弃时调用，幂等）。"""
    if not conversation_id:
        return
    _MEM_PENDING.pop(conversation_id, None)
    try:
        r = _redis()
        try:
            r.delete(f"llm:plan_pending:{conversation_id}")
        finally:
            r.close()
    except Exception:  # noqa: BLE001
        pass