"""确认点挂起-恢复状态（Redis 实现，plan §8.4；与 cancel.py 同质同设施）。

执行循环中子 agent 调 request_user_confirm 工具时：
1. `create_confirm` 写确认请求（key `llm:confirm:{confirm_id}`）：confirm_id +
   问题 + 选项 + 所属会话/agent，TTL=AGENT_CONFIRM_TIMEOUT；
2. SSE 通道推送 agent_confirm_request 事件 -> 前端弹确认框；
3. 用户经 `POST /llm/confirm` 提交答复 -> `answer_confirm` 写应答信箱
   （key `llm:confirm:answer:{confirm_id}`）；
4. 执行循环 `wait_answer` 轮询信箱拿到答复，回灌子 agent 继续跑；超时按拒绝
   处理（走熔断路径 + notice）。

跨 worker 一致性：SSE 长连接与 confirm 上行通常落在不同 gunicorn worker，
必须经 Redis 传递；Redis 不可用时降级**进程内存字典**（单 worker 可用，
多 worker 下 confirm 答复可能丢失 -> 超时熔断），与 cancel.py 优雅降级一致。
"""
import logging
import time
import uuid

from django.conf import settings

logger = logging.getLogger(__name__)

# Redis 不可用降级：进程内存字典（断连不可跨 worker，仅保证单进程可用）
_MEM_CONFIRMS: dict = {}
_MEM_ANSWERS: dict = {}


def _redis():
    import redis as redis_lib

    return redis_lib.Redis.from_url(
        settings.CELERY_BROKER_URL, protocol=2,
        socket_connect_timeout=1, socket_timeout=1, health_check_interval=0,
    )


def _timeout() -> int:
    return getattr(settings, "AGENT_CONFIRM_TIMEOUT", 300)


def create_confirm(conversation_id, agent, question, options=None,
                   content=None) -> str:
    """登记一个确认点，返回 confirm_id（Redis 失败也返回 id，仅降级内存）。

    `content`：可选附加内容 dict（如 VLM 精修确认的原面/精修面预览图 base64），
    经 payload 传给前端渲染与 /confirm 重展示；可不传（兼容旧调用，无破坏）。
    """
    confirm_id = uuid.uuid4().hex
    payload = {
        "confirm_id": confirm_id,
        "conversation_id": conversation_id,
        "agent": agent,
        "question": str(question or ""),
        "options": list(options or []),
        "content": dict(content) if isinstance(content, dict) else None,
        "created_at": time.time(),
    }
    try:
        r = _redis()
        try:
            r.setex(f"llm:confirm:{confirm_id}", _timeout(), _dumps(payload))
        finally:
            r.close()
    except Exception:  # noqa: BLE001 -- 降级内存，不阻断
        logger.warning("确认点写入 Redis 失败（降级进程内存，多 worker 下可能不可达）")
        _MEM_CONFIRMS[confirm_id] = payload
    return confirm_id


def get_confirm(confirm_id):
    """取确认请求（供 /llm/confirm 校验与前端重展示）；不存在返回 None。"""
    if not confirm_id:
        return None
    try:
        r = _redis()
        try:
            raw = r.get(f"llm:confirm:{confirm_id}")
            return _loads(raw) if raw else None
        finally:
            r.close()
    except Exception:  # noqa: BLE001
        return _MEM_CONFIRMS.get(confirm_id)


def answer_confirm(confirm_id, approved: bool, feedback: str = None) -> bool:
    """提交用户答复到应答信箱；确认点不存在/已过期返回 False。"""
    if get_confirm(confirm_id) is None:
        return False
    answer = {
        "confirm_id": confirm_id,
        "approved": bool(approved),
        "feedback": (feedback or "").strip() or None,
        "answered_at": time.time(),
    }
    try:
        r = _redis()
        try:
            r.setex(f"llm:confirm:answer:{confirm_id}", _timeout(), _dumps(answer))
        finally:
            r.close()
    except Exception:  # noqa: BLE001
        logger.warning("确认答复写入 Redis 失败（降级进程内存）")
        _MEM_ANSWERS[confirm_id] = answer
    return True


def peek_answer(confirm_id):
    """非阻塞查应答信箱；无答复返回 None。"""
    if not confirm_id:
        return None
    try:
        r = _redis()
        try:
            raw = r.get(f"llm:confirm:answer:{confirm_id}")
            return _loads(raw) if raw else None
        finally:
            r.close()
    except Exception:  # noqa: BLE001
        return _MEM_ANSWERS.get(confirm_id)


def wait_answer(confirm_id, *, timeout=None, poll_interval=1.0, cancel_check=None,
                on_poll=None):
    """阻塞轮询应答信箱直到有答复/超时/取消。

    返回 {"approved": bool, "feedback": str|None, "timeout": bool}；
    超时按拒绝语义返回（approved=False, timeout=True，调用方走熔断 + notice）；
    cancel_check 命中抛 LlmCancelled（由上层转为 cancelled 响应）。
    on_poll：每次轮询回调（SSE 层借机发心跳），可不传。
    """
    from .llm_client import LlmCancelled

    deadline = time.monotonic() + (timeout if timeout is not None else _timeout())
    while True:
        if cancel_check is not None and cancel_check():
            raise LlmCancelled("用户已停止本轮对话")
        answer = peek_answer(confirm_id)
        if answer is not None:
            finish(confirm_id)
            return {
                "approved": bool(answer.get("approved")),
                "feedback": answer.get("feedback"),
                "timeout": False,
            }
        if time.monotonic() >= deadline:
            finish(confirm_id)
            return {"approved": False, "feedback": None, "timeout": True}
        if on_poll is not None:
            on_poll()
        time.sleep(poll_interval)


def finish(confirm_id):
    """确认完成：清理确认请求与应答信箱（幂等）。"""
    if not confirm_id:
        return
    _MEM_CONFIRMS.pop(confirm_id, None)
    _MEM_ANSWERS.pop(confirm_id, None)
    try:
        r = _redis()
        try:
            r.delete(f"llm:confirm:{confirm_id}", f"llm:confirm:answer:{confirm_id}")
        finally:
            r.close()
    except Exception:  # noqa: BLE001
        pass


def _dumps(payload) -> str:
    import json

    return json.dumps(payload, ensure_ascii=False)


def _loads(raw):
    import json

    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return None
