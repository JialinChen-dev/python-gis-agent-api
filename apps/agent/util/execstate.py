"""跨会话执行游标（Redis 实现，阶段四 §8.8；与 cancel.py/confirm.py 同质同设施）。

执行循环（SSE `/stream`）的进度状态，供**跨会话恢复**与**并发防重**：

- `begin_exec`：原子登记执行游标（SET NX）。他人持有且 fresh active → `busy`（防
  同会话并发双流，create 前置 409）；同 `run_token` 重入 → 幂等 `ok`；stale
  （heartbeat 超 `AGENT_EXEC_STALE_SECONDS`，如进程重启后半死执行）或 terminal
  → **接管**（复用 done_indices/trace、保留 pending_confirm，继续未完成步骤）；
- `touch_exec`：心跳续期（刷 heartbeat + 重置 TTL）。确认挂起期间靠
  `wait_answer` 的 `on_poll` 持续调用，保证挂起期游标不过期、不被误判 stale；
- `append_trace`/`mark_done`/`set_pending_confirm`/`clear_pending_confirm`：逐步
  记录已完成步骤、trace 与当前挂起的确认点，供断连重连跳过已完成、续等同一确认点；
- `finish_exec`：终态落库（done/cancelled/error，保留一小段 TTL 供前端读状态）。

Redis key `llm:exec:{agent}:{conversation_id}`；Redis 不可用降级**进程内存字典**
`_MEM_EXEC`（单进程内可用，可支撑同进程重连；跨进程/重启降级为「无游标→全新
执行」，永不崩溃），与 cancel/confirm 的优雅降级一致。
"""
import logging
import time
import uuid

from django.conf import settings

logger = logging.getLogger(__name__)

# 终态取值白名单
_TERMINAL_STATUSES = ("done", "cancelled", "error")

# Redis 不可用降级：进程内存游标（断连不可跨 worker）
_MEM_EXEC: dict = {}

_DEFAULT_AGENT = "llm_param"


def _redis():
    import redis as redis_lib

    return redis_lib.Redis.from_url(
        settings.CELERY_BROKER_URL, protocol=2,
        socket_connect_timeout=1, socket_timeout=1, health_check_interval=0,
    )


def _key(conversation_id, agent=_DEFAULT_AGENT) -> str:
    return f"llm:exec:{agent}:{conversation_id}"


def _ttl() -> int:
    return int(getattr(settings, "AGENT_EXEC_TTL", 30))


def _stale_after() -> int:
    return int(getattr(settings, "AGENT_EXEC_STALE_SECONDS", 60))


def _now() -> float:
    return time.time()


def _gensid() -> str:
    return uuid.uuid4().hex


def _dumps(state) -> str:
    import json

    return json.dumps(state, ensure_ascii=False)


def _loads(raw):
    import json

    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return None


def _read(conversation_id, agent=_DEFAULT_AGENT):
    """读取游标状态；无游标/Redis 异常返回 None（降级内存）。"""
    key = _key(conversation_id, agent)
    try:
        r = _redis()
        try:
            raw = r.get(key)
            return _loads(raw) if raw else None
        finally:
            r.close()
    except Exception:  # noqa: BLE001
        return _MEM_EXEC.get(key)


def _write(conversation_id, agent, state, *, nx=False) -> bool:
    """写游标状态。nx=True 时用 SET NX（原子占位，False=已被他人占用）。
    Redis 失败降级内存（视为成功，nx 失败仍返回 False 以支持并发防重）。"""
    key = _key(conversation_id, agent)
    try:
        r = _redis()
        try:
            raw = _dumps(state)
            if nx:
                return r.set(key, raw, ex=_ttl(), nx=True)
            r.setex(key, _ttl(), raw)
            return True
        finally:
            r.close()
    except Exception:  # noqa: BLE001
        logger.warning("执行游标写入失败（降级进程内存）")
        _MEM_EXEC[key] = dict(state)
        return True


def _is_owned_alive(state) -> bool:
    """游标是否为他人持有且 fresh active（heartbeat 未超 stale 阈值）。"""
    if state.get("status") != "active":
        return False
    try:
        hb = float(state.get("heartbeat", 0) or 0)
    except (TypeError, ValueError):
        hb = 0
    return (_now() - hb) < _stale_after()


# ---------------- 公开 API ----------------
def begin_exec(conversation_id, agent=_DEFAULT_AGENT, steps=None, run_token=None) -> dict:
    """原子登记执行游标，返回 {"status":"ok","token":str} 或 {"status":"busy"}。

    - 他人持有且 fresh active：busy（不同 run_token）；同 run_token 重入幂等返回 ok；
    - stale（heartbeat 超阈值）或终态：接管（复用已完成 trace/done、保留 pending_confirm）；
    - 无游标：新建（SET NX 原子防并发双建）。
    """
    token = run_token or _gensid()
    existing = _read(conversation_id, agent)

    if existing is not None and _is_owned_alive(existing):
        if existing.get("run_token") == token:
            # 同 token 续跑：心跳续期后幂等 ok
            existing["heartbeat"] = _now()
            _write(conversation_id, agent, existing)
            return {"status": "ok", "token": token}
        return {"status": "busy", "conversation_id": conversation_id}

    state = {
        "status": "active",
        "agent": agent,
        "created_at": _now(),
        "run_token": token,
        "steps": list(steps or []),
        "done_indices": [],
        "trace": [],
        "pending_confirm": None,
        # Lead 主循环轮次（plan §12.8）：断连重连续跑当前轮，不重头
        "loop_round": 0,
        "heartbeat": _now(),
    }
    if existing is not None:
        # 接管：复用已完成进度与挂起确认，续跑未完成步骤
        state["done_indices"] = list(existing.get("done_indices") or [])
        state["trace"] = list(existing.get("trace") or [])
        state["loop_round"] = int(existing.get("loop_round") or 0)
        pc = existing.get("pending_confirm")
        if pc and pc.get("confirm_id"):
            state["pending_confirm"] = pc

    created = _write(conversation_id, agent, state, nx=True)
    if not created:
        # 并发下他人抢先写入：重新判定是否仍 active 被占用
        cur = _read(conversation_id, agent)
        if cur is not None and _is_owned_alive(cur):
            return {"status": "busy", "conversation_id": conversation_id}
    return {"status": "ok", "token": token}


def is_busy(conversation_id, agent=_DEFAULT_AGENT) -> bool:
    """当前是否有他人持有且 fresh active 的执行游标（供 /stream 前置 409）。"""
    state = _read(conversation_id, agent)
    return bool(state is not None and _is_owned_alive(state))


def get_exec(conversation_id, agent=_DEFAULT_AGENT):
    """取游标状态（含 done_indices/trace/pending_confirm/heartbeat）；无则 None。"""
    return _read(conversation_id, agent)


def touch_exec(conversation_id, agent=_DEFAULT_AGENT) -> bool:
    """心跳续期：刷 heartbeat + 重置 TTL（确认挂起期等场景防游标过期/误判 stale）。"""
    state = _read(conversation_id, agent)
    if state is None:
        return False
    state["heartbeat"] = _now()
    return _write(conversation_id, agent, state)


def append_trace(conversation_id, agent, step_index, entry) -> bool:
    """记录一条委派 trace（按 index 覆盖，供断连恢复展示已完成步骤）。"""
    state = _read(conversation_id, agent)
    if state is None:
        return False
    trace = [t for t in state.get("trace", []) if t.get("index") != step_index]
    trace.append({**dict(entry or {}), "index": step_index})
    state["trace"] = trace
    state["heartbeat"] = _now()
    return _write(conversation_id, agent, state)


def mark_done(conversation_id, agent, step_index) -> bool:
    """标记某步骤已完成（供重连跳过）。"""
    state = _read(conversation_id, agent)
    if state is None:
        return False
    done = state.setdefault("done_indices", [])
    if step_index not in done:
        done.append(step_index)
    state["heartbeat"] = _now()
    return _write(conversation_id, agent, state)


def set_pending_confirm(conversation_id, agent, confirm_id, step_index=None) -> bool:
    """记录当前挂起的确认点（供断连后复用同一 confirm_id 续等）。"""
    state = _read(conversation_id, agent)
    if state is None:
        return False
    state["pending_confirm"] = {"confirm_id": confirm_id, "step_index": step_index}
    state["heartbeat"] = _now()
    return _write(conversation_id, agent, state)


def clear_pending_confirm(conversation_id, agent=_DEFAULT_AGENT) -> bool:
    """清除挂起确认点（确认已答复、恢复执行后调用）。"""
    state = _read(conversation_id, agent)
    if state is None:
        return False
    state["pending_confirm"] = None
    return _write(conversation_id, agent, state)


def set_loop_round(conversation_id, agent=_DEFAULT_AGENT, loop_round=0) -> bool:
    """记录 Lead 主循环当前轮次（plan §12.8），供断连重连续跑当前轮。"""
    state = _read(conversation_id, agent)
    if state is None:
        return False
    state["loop_round"] = int(loop_round or 0)
    state["heartbeat"] = _now()
    return _write(conversation_id, agent, state)


def get_loop_round(conversation_id, agent=_DEFAULT_AGENT) -> int:
    """取当前主循环轮次（无游标/降级返回 0，绝不抛）。"""
    state = _read(conversation_id, agent)
    try:
        return int((state or {}).get("loop_round") or 0)
    except (TypeError, ValueError):
        return 0


def finish_exec(conversation_id, agent=_DEFAULT_AGENT, status="done") -> bool:
    """执行循环结束：终态落游标（done/cancelled/error）。终态保留一小段 TTL 供前端读。"""
    if status not in _TERMINAL_STATUSES:
        status = "done"
    state = _read(conversation_id, agent)
    if state is None:
        return False
    state["status"] = status
    state["heartbeat"] = _now()
    return _write(conversation_id, agent, state)