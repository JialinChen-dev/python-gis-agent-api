"""执行循环 SSE 长连接端点（plan §8.2/§8.4/§8.5）。

- `POST /api/v1/llm/stream`：SSE 长连接，按已确认计划连续委派子 agent，
  事件流：plan / agent_started / agent_finished / agent_confirm_request /
  agent_trace / done（取消为 cancelled）。
- `POST /api/v1/llm/confirm`：确认点上行，body `confirm_id + approved + feedback`，
  写入 util/confirm.py 应答信箱，SSE 侧 wait_answer 轮询拿到后恢复子 agent。

**SSE + 同步 Django 的实现**：执行循环跑在**后台线程**（Thread），与 SSE 生成器
通过 `queue.Queue` 通信——confirm_handler 把 `agent_confirm_request` 事件放入队列
再阻塞 wait_answer；生成器从队列读出事件逐个 yield。后台线程结束时
`close_old_connections()` 归还 DB 连接（threading 下 Django 每线程独立连接）。

`Conversation.status` 状态机（plan §8.5）：executing → done / cancelled。
"""
import json
import logging
import queue
import shutil
import threading
import time
import uuid
from pathlib import Path

from django.conf import settings
from django.db import close_old_connections
from django.http import StreamingHttpResponse
from rest_framework import status, viewsets
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.response import Response

from apps.api.v1.common.serializers import sanitize_filename
from apps.agent.agents.llm_param.agent import _last_parse_result
from apps.agent.agents.llm_param.orchestrate import _run_parallel_delegation
from apps.agent.models import Conversation
from apps.agent.util import cancel, execstate
from apps.agent.util.confirm import answer_confirm, create_confirm, wait_answer
from apps.agent.util.llm_client import LlmCancelled
from apps.agent.workflow import (
    get_workflow,
    journal as wf_journal,
    resume as wf_resume,
    runtime as wf_runtime,
    states as wf_states,
)

from .serializers import (
    ConfirmRequestSerializer,
    StreamRequestSerializer,
)

logger = logging.getLogger(__name__)

_AGENT = "llm_param"
# WorkflowTool 模式固定以 lead 为执行归属（cancel/execstate/journal 键）
_WF_AGENT = "lead"


def _sse(event, data) -> str:
    """序列化一个 SSE 事件：`data: {"event": ..., ...}\n\n`。"""
    payload = {"event": event, **(data or {})}
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


# Lead 编排自有任务（_lead_owned）报告等待上限（秒）：算法任务 ct0 由 celery `.delay` 异步入队，
# 内联报告生成前必须等它产出 result_files（`fn.delay` 不阻塞；report agent 从任务现有数据读素材）。
_INLINE_REPORT_WAIT_SECONDS = 180
# 终态集合：任务到达这些状态即视为「结果已定」，可安全生成报告（PENDING 仍在执行/入队）
_INLINE_TERMINAL = frozenset(
    {"success", "failed", "reviewed", "rejected", "pending_review"}
)


def _inline_report(task_id, event_sink, cancel_check=None, wait_seconds=None):
    """执行循环内进程内生成报告（Lead 编排自有任务的可见兜底，与信号链 `_lead_owned` 跳过对偶）。

    算法任务 `ct0` 异步执行：先**有界等待**到终态且 result_files 就绪（可被取消；超时降级，
    绝不无限阻塞），再生产报告并发 `report_ready` 事件。任何异常/降级 → 事件带
    `degraded`/`reason` 明确下发，绝不静默（§13 红线：报告失败不中断主链路）。
    返回报告 dict 或 None（降级）。
    """
    from apps.agent.tasks.report import run_task_report_impl
    from apps.foundation.models import TaskResult

    wait_secs = wait_seconds if wait_seconds is not None \
        else int(getattr(settings, "LEAD_INLINE_REPORT_WAIT_SECONDS", _INLINE_REPORT_WAIT_SECONDS))
    deadline = time.monotonic() + max(0, wait_secs)
    task = None
    while True:
        if cancel_check is not None and cancel_check():
            from apps.agent.util.llm_client import LlmCancelled
            raise LlmCancelled("用户已停止内联报告生成")
        task = TaskResult.objects.filter(pk=task_id).first()
        if task is None:
            break
        if task.status in _INLINE_TERMINAL and (task.result_files or task.status != "success"):
            break
        if time.monotonic() >= deadline:
            break  # 有界等待：未到终态即超时
        time.sleep(1.5)
    if task is None:
        event_sink("report_ready", {"task_id": task_id, "degraded": True,
                                    "reason": "任务不存在，无法生成报告"})
        return None
    if task.status not in _INLINE_TERMINAL or (task.status == "success" and not task.result_files):
        # 超时仍未产出结果 → 降级（有限等待绝不无限阻塞），保留 lead_exec 已下发的任务状态
        event_sink("report_ready", {"task_id": task_id, "degraded": True,
                                    "reason": "等待算法任务产出结果超时，报告未生成（任务可能仍在执行）"})
        return None
    try:
        task, report = run_task_report_impl(task_id)
    except Exception as exc:  # noqa: BLE001 —— 报告生成失败降级，绝不中断执行主链路
        logger.warning("执行循环内联报告生成失败（task %s）: %s", task_id, exc, exc_info=True)
        event_sink("report_ready", {"task_id": task_id, "degraded": True,
                                    "reason": f"报告生成失败：{exc}"})
        return None
    if report is None:
        event_sink("report_ready", {"task_id": task_id, "degraded": True,
                                    "reason": "报告生成未返回结果"})
        return None
    degraded = bool(report.get("degraded")) if isinstance(report, dict) else False
    event_sink("report_ready", {
        "task_id": task_id,
        "report": report if not degraded else None,
        "degraded": degraded,
        "reason": report.get("reason") if isinstance(report, dict) else "",
    })
    return report if not degraded else None


class StreamViewSet(viewsets.ViewSet):
    """执行循环 SSE 长连接端点。POST /api/v1/llm/stream"""

    parser_classes = [MultiPartParser, FormParser]
    serializer_class = StreamRequestSerializer

    def create(self, request):
        serializer = self.serializer_class(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        conversation_id = data["conversation_id"]
        message = data.get("message") or ""
        tif_file = data.get("tif_file")
        workflow_run_id = data.get("workflow_run_id")
        is_workflow = bool(workflow_run_id)

        try:
            # 按 pk 取会话（Lead 已收养为 agent=lead，勿再按 llm_param 过滤）
            convo = Conversation.objects.get(pk=conversation_id)
        except Conversation.DoesNotExist:
            return Response(
                {"error": "会话不存在", "status_code": status.HTTP_404_NOT_FOUND},
                status=status.HTTP_404_NOT_FOUND,
            )

        if is_workflow:
            # WorkflowTool 模式：journal 校验（会话一致防串用）+ workflow 编译产物
            wf_state, workflow = wf_resume.load_for_resume(workflow_run_id, conversation_id)
            if workflow is None:
                return Response(
                    {"error": "工作流运行不存在或会话不一致",
                     "status_code": status.HTTP_404_NOT_FOUND},
                    status=status.HTTP_404_NOT_FOUND,
                )
            run_agent = _WF_AGENT
            steps = [_node_id(n) for n in workflow["nodes"]]
        else:
            run_agent = _AGENT
            workflow = None
            plan_steps = (data.get("plan") or {}).get("steps") or []
            # 步骤数受 AGENT_DELEGATE_MAX_ROUNDS 截断，与执行循环保持同一 index 空间（游标对位）
            steps = list(plan_steps)[:getattr(settings, "AGENT_DELEGATE_MAX_ROUNDS", 3)]

        # 跨会话执行游标：同会话已有 active 执行 → 409 防重；断开（stale/终态）→ 接管恢复进度
        begin = execstate.begin_exec(conversation_id, run_agent, steps)
        if begin["status"] == "busy":
            return Response(
                {"error": "该会话正在执行中，请稍后再试", "status_code": status.HTTP_409_CONFLICT},
                status=status.HTTP_409_CONFLICT,
            )

        # 全量 TIF（双时相/多时相）：tif_files 逐个落盘、tif_refs 直接复用；请求结束即清理。
        # 主影像 tif_path=首张（前期/基线）供 vlm_vector/planner；全量 tif_paths 供 execute_algorithm
        # 建任务（input_files 收全量时相）。刷新恢复条目（无 raw File）经 tif_refs 复用。
        tif_path = None
        tif_paths = []
        tmp_dir = None
        # 主影像 = 前端 uploadFiles[0]（tif_file / tif_ref），可为恢复条目（previewRef）或新上传 raw File。
        primary_file = data.get("tif_file")
        primary_ref = data.get("tif_ref")
        files = list(data.get("tif_files") or [])
        refs = list(data.get("tif_refs") or [])
        seen = set()

        def _write_tif(f):
            nonlocal tmp_dir
            if tmp_dir is None:
                tmp_dir = Path(settings.MEDIA_ROOT) / "stream" / uuid.uuid4().hex
                tmp_dir.mkdir(parents=True, exist_ok=True)
            dest = tmp_dir / sanitize_filename(f.name)
            with open(dest, "wb") as buf:
                for chunk in f.chunks(chunk_size=8 * 1024 * 1024):
                    buf.write(chunk)
            return str(dest)

        def _add(p):
            key = Path(p).name
            if p and key and key not in seen:
                seen.add(key)
                tif_paths.append(p)

        # 主影像（首张=前期/基线）恒排最前——保证 vlm/planner 取首张的 spec 语义在混排
        # （首条为恢复条目 previewRef、后加新 raw File）下不破（review c1）。先写主影像再补其余，按 basename 去重。
        if primary_file:
            _add(_write_tif(primary_file))
        elif primary_ref:
            _add(str(primary_ref))
        for f in files:
            if sanitize_filename(getattr(f, "name", "") or "") in seen:
                continue  # 主影像 raw 已写（同名）
            _add(_write_tif(f))
        for r in refs:
            r = str(r) if r else ""
            if not r or (primary_ref and r == str(primary_ref)):
                continue  # 主影像 ref 已排最前
            _add(r)
        tif_path = tif_paths[0] if tif_paths else None

        # 会话上下文：上一轮解析出的模块/参数/区域（供 vlm_vector 步骤解析参照面）
        prev_module, prev_params = _last_parse_result(convo)

        # 清理历史取消标记，避免上一轮遗留影响本轮执行循环
        cancel.clear(conversation_id, agent=run_agent)

        def event_stream():
            outbox = queue.Queue()

            def run_execution():
                try:
                    if is_workflow:
                        _run_workflow_loop(
                            conversation_id, workflow_run_id, tif_path, outbox,
                        )
                    else:
                        _run_loop(
                            conversation_id, steps, message, tif_path, tif_paths,
                            prev_module, prev_params, outbox,
                        )
                except LlmCancelled:
                    _mark_cancelled(conversation_id)
                    outbox.put(("cancelled", {
                        "conversation_id": conversation_id,
                        "message": "执行循环已停止",
                    }))
                except Exception as exc:  # noqa: BLE001 —— 兜底：任何异常转 error 事件
                    logger.exception("执行循环异常")
                    outbox.put(("error", {"message": f"执行循环异常：{exc}"}))
                finally:
                    close_old_connections()
                    # 临时目录清理放 worker 侧 finally：客户端断开（GeneratorExit）时
                    # worker 可能仍在消费这些 TIF（VLM/planner/任务复制），由 worker
                    # 真正退出后再删，杜绝「stream/<uuid> 影像被提前删除」。
                    if tmp_dir:
                        shutil.rmtree(tmp_dir, ignore_errors=True)

            worker = threading.Thread(target=run_execution, daemon=True)
            worker.start()

            try:
                while worker.is_alive() or not outbox.empty():
                    try:
                        event_name, payload = outbox.get(timeout=1)
                    except queue.Empty:
                        continue
                    yield _sse(event_name, payload)
            finally:
                # 只等待、不删目录：worker 未结束（客户端断开）时其 finally 兜底清理
                worker.join(timeout=5)

        response = StreamingHttpResponse(
            event_stream(),
            content_type="text/event-stream; charset=utf-8",
        )
        response["Cache-Control"] = "no-cache"
        response["X-Accel-Buffering"] = "no"  # nginx 关闭缓冲，保证 SSE 实时推送
        return response


def _mark_cancelled(conversation_id):
    try:
        convo = Conversation.objects.get(pk=conversation_id)
        convo.status = Conversation.Status.CANCELLED
        convo.save(update_fields=["status", "updated_at"])
    except Conversation.DoesNotExist:  # noqa: BLE001
        pass


def _node_id(node) -> str:
    """编译产物节点 id（dataclass 或 dict 兼容）。"""
    return getattr(node, "id", None) if not isinstance(node, dict) else node.get("id")


def _run_workflow_loop(conversation_id, run_id, tif_path, outbox):
    """WorkflowTool 模式执行循环（后台线程）：journal + 链式执行 + SSE 事件。

    （docs/WorkflowTool工作流工具方案.md §5 ③-⑦）复用现有 outbox / confirm_factory /
    execstate 结构，执行载体为代码层 `runtime.run_workflow`：

    - 事件：workflow_started（首事件，带 run_id/steps 数）→ agent_started /
      agent_finished（payload 扩展 cache_hit）/ agent_trace → done（含 workflow_summary）；
    - 断连重连：begin_exec 接管（stale/终态）+ journal steps 作 resume_steps
      （同 id+hash 且结果在 → 缓存复用，未改步骤不发子 agent）；
    - 取消：每步 cancel.check（round+loop）；LlmCancelled → journal/游标落 cancelled
      后上抛（外层转 cancelled 事件，不被熔断吞掉）；
    - 单步异常熔断降级（status=degraded 记 trace + degradations），继续后续步骤。
    """
    agent = _WF_AGENT
    cancel_check = lambda: cancel.check(conversation_id, agent=agent)  # noqa: E731

    state = wf_journal.read_state(run_id)
    workflow = get_workflow(state.get("workflow_id")) if state else None
    if state is None or workflow is None:
        outbox.put(("error", {"message": f"工作流运行 {run_id} 不存在或已过期"}))
        return

    convo = Conversation.objects.get(pk=conversation_id)
    convo.status = Conversation.Status.EXECUTING
    convo.save(update_fields=["status", "updated_at"])

    state["status"] = wf_states.RUNNING
    wf_journal.write_state(run_id, state)
    steps_ids = [_node_id(n) for n in workflow["nodes"]]
    outbox.put(("workflow_started", {
        "run_id": run_id,
        "workflow_id": workflow["id"],
        "conversation_id": conversation_id,
        "steps": steps_ids,
    }))

    # resume 素材：journal 已完成步骤（哈希缓存判定）+ execstate 挂起确认（续等原 confirm_id）
    resume_steps = [
        s for s in (state.get("steps") or [])
        if s.get("status") in ("done", "ok", wf_states.DONE)
    ]
    exec_state = execstate.get_exec(conversation_id, agent) or {}
    pending = exec_state.get("pending_confirm") or {}
    resume_step, resume_id = pending.get("step_index"), pending.get("confirm_id")

    def event_sink(ev, payload):
        """SSE 事件写 outbox；同步推进执行游标（trace/mark_done）。"""
        outbox.put((ev, payload))
        if ev == "agent_finished":
            execstate.mark_done(conversation_id, agent, payload.get("index"))
        elif ev == "agent_trace":
            execstate.append_trace(conversation_id, agent, payload.get("index"), payload)

    def confirm_factory(agent_name, step_id):
        """每节点独立确认点（复用 confirm.py 挂起-恢复 + journal 冗余持久化）。"""
        rerun = [0]  # 该确认点用户提交修改建议的重跑轮次计数（前端「重跑中 · 第N轮」）
        def handler(question, options, content=None):
            confirm_id = resume_id if (step_id == resume_step and resume_id) else None
            if confirm_id is None:
                confirm_id = create_confirm(
                    conversation_id, agent_name, question, options, content=content)
            execstate.set_pending_confirm(conversation_id, agent, confirm_id, step_id)
            wf_journal.set_pending_confirm(run_id, confirm_id, step_id)
            outbox.put(("agent_confirm_request", {
                "confirm_id": confirm_id,
                "agent": agent_name,
                "question": question,
                "options": options,
                "content": content,
            }))
            answer = wait_answer(
                confirm_id, cancel_check=cancel_check,
                on_poll=lambda: execstate.touch_exec(conversation_id, agent),
            )
            # 用户提交修改建议（feedback 非空）→ 该节点带反馈重跑，即时下发 agent_rerun
            if (answer.get("feedback") or "").strip():
                rerun[0] += 1
                event_sink("agent_rerun", {"index": step_id, "round": rerun[0]})
            execstate.clear_pending_confirm(conversation_id, agent)
            wf_journal.clear_pending_confirm(run_id)
            return {"ok": bool(answer.get("approved")), "feedback": answer.get("feedback")}
        return handler

    try:
        out = wf_runtime.run_workflow(
            workflow, run_id, conversation_id, state.get("inputs") or {},
            ctx={"tif_path": tif_path},
            event_sink=event_sink,
            confirm_factory=confirm_factory,
            cancel_check=cancel_check,
            resume_steps=resume_steps,
        )
    except LlmCancelled:
        wf_journal.mark_terminal(run_id, wf_states.CANCELLED)
        execstate.finish_exec(conversation_id, agent, "cancelled")
        raise
    except Exception:  # noqa: BLE001 —— 工作流级异常：journal/游标落 failed 后上抛
        logger.exception("workflow 执行异常（run=%s）", run_id)
        wf_journal.mark_terminal(run_id, wf_states.FAILED)
        execstate.finish_exec(conversation_id, agent, "error")
        raise

    # 终态：journal summary（审计/query_workflow）+ 会话 done + 游标 done + done 事件
    final_state = wf_journal.read_state(run_id) or {}
    final_state["status"] = wf_states.DONE
    final_state["summary"] = {
        "workflow_id": workflow["id"],
        "steps": [
            {"id": t.get("node"), "status": t.get("status"),
             "cache_hit": bool(t.get("cache_hit"))}
            for t in out["agent_trace"]
        ],
    }
    wf_journal.write_state(run_id, final_state)

    convo.status = Conversation.Status.DONE
    convo.save(update_fields=["status", "updated_at"])
    execstate.finish_exec(conversation_id, agent, "done")
    outbox.put(("done", {
        "conversation_id": conversation_id,
        "agent_trace": out["agent_trace"],
        "degradations": out["degradations"] or [],
        "workflow_summary": final_state["summary"],
    }))


def _establish_context(convo, plan_steps, cancel_check):
    """用会话最近 user 消息跑工具循环，建立 module/params 上下文（无前置 parse 时）。

    从计划确认直接进入执行循环时，会话只有「计划」assistant 消息、无 parse 结果，
    导致 vlm_vector 参照面解析缺 province/area_name。这里复用 llm_param 的工具循环，
    以最近 user 消息（原需求）跑一轮，产出 module/params。
    工具循环失败/未产出 → 返回 (None, None)，委派时参照面传 None 走熔断，不阻断。
    """
    from apps.agent.agents.llm_param.prompts import _system_prompt

    from apps.agent.agents import get_agent

    param_agent = get_agent("llm_param")
    if param_agent is None:
        return None, None
    last_user = convo.messages.filter(role="user").order_by("-id").first()
    if last_user is None:
        return None, None
    msgs = [{"role": "system", "content": _system_prompt()}]
    msgs.append({"role": "user", "content": last_user.content})
    # 计划步骤中若有 module，作为初始模块提示（缺省让 select_module 决定）
    # 步骤 inputs.module 常是 lead_decide 写的中文 display name（如 clip_connectfunc→
    # "水域连通性分析"），归一化回模块 key 再提示，避免 select_module 误判；归一化失败留 None。
    from apps.agent.agents.lead.orchestrate import _normalize_module_key

    module = None
    for s in plan_steps or []:
        m = (s.get("inputs") or {}).get("module")
        if m:
            module = _normalize_module_key(m) or module
            break
    try:
        result = param_agent._run_tool_loop(msgs, module, cancel_check=cancel_check)
        return result.get("module"), result.get("params")
    except Exception as exc:  # noqa: BLE001 —— 上下文建立失败不阻断执行循环
        logger.warning("stream 上下文建立失败: %s", exc)
        return None, None


def _infer_default_province(module):
    """参照模块默认省份推断：单省参照库时回填唯一省份（如"永定河→北京市"）。

    执行参数缺 province 时，算法（clip_connectfunc 等）按参照库 model_type 查询河流
    参照矢量必须带 province。若参照库仅含一个省份（常见单省部署），直接回填该省，
    避免"水资源过度开发检测必须提供 province"必挂。多省/无候选返回 None（不臆断）。
    """
    if not module:
        return None
    try:
        from apps.foundation.geo.ref_vector import REF_MODEL_TYPES, query_ref_candidates
        model_type = REF_MODEL_TYPES.get(module)
        if not model_type:
            return None
        cands = query_ref_candidates(model_type=model_type)
        provinces = cands.get("provinces") or []
        if len(provinces) == 1:
            return provinces[0]
    except Exception:  # noqa: BLE001 —— 推断失败不阻断执行
        logger.warning("回填默认省份失败（模块 %s）", module, exc_info=True)
    return None


def _ensure_guaranteed_delegation(steps, module, params, tif_path, message=None):
    """TIF 检测需求的委派步骤补齐保证：恒含 planner + vlm_vector（对齐 `_build_todo` 语义，
    与计划卡展示条一致）。LLM lead_decide 的 steps 常只给「参数提取」等伪步骤、漏真实
    vlm_vector/planner 委派——直接按提交 steps 跑会导致执行阶段无 vlm 勾画事件（LIVE 恒空）。

    仅补缺失的 agent 步、不覆盖 LLM 已给步骤；返回新 steps。**必须【前置】**：委派引擎
    `_run_parallel_delegation` 内部会再按 `AGENT_DELEGATE_MAX_ROUNDS` 截断，追加在末尾的
    保证步在 LLM 已排满真实 agent 步时会被截掉（vlm 仍不委派），前置则永不截断。"""
    if not module or not tif_path:
        return steps
    # 按模块工作流 profile 剪除全幅无参照模块（est_ph 等）误排的 planner/vlm 步，
    # 仅保留 profile.delegates 允许的委派（Lead 直属 execute 承担执行）。
    from apps.agent.agents.llm_param.schemas import module_workflow_profile as _profile
    allowed = set(_profile(module).get("delegates") or [])
    steps = [
        s for s in steps
        if s.get("agent") not in ("planner", "vlm_vector") or s.get("agent") in allowed
    ]
    from apps.agent.agents.lead.orchestrate import _build_todo as _lead_build_todo
    have_agents = {
        s.get("agent") for s in steps
        if isinstance(s, dict) and s.get("agent")
    }
    guaranteed = [
        w for w in _lead_build_todo(1, module, params or {}, tif_path, message)
        if w.get("agent") and w.get("agent") not in have_agents
    ]
    if not guaranteed:
        return steps
    merged = guaranteed + [s for s in steps if isinstance(s, dict)]
    logger.info("执行循环补齐委派保证步: %s（模块=%s, 有TIF=%s）",
                [s.get("agent") for s in guaranteed], module, bool(tif_path))
    return merged


def _run_loop(conversation_id, steps, message, tif_path, tif_paths,
              prev_module, prev_params, outbox):
    """执行循环（阶段四 §8.8，后台线程内运行）：按 agent 分组并行委派 + 游标恢复。

    - 游标恢复：create() 已 begin_exec；此处读取 done_indices 跳过已完成步骤、
      复用 pending_confirm 的 confirm_id 续等（应答仍在 Redis 则立即恢复）；
    - 并行委派复用 `_run_parallel_delegation`（同 agent 串行、组间并发）；
    - event_sink 包装：SSE 事件进 outbox，同步做 execstate append_trace/mark_done；
    - 取消仍走 cancel.check（round+loop），任一步命中 LlmCancelled 由后台线程外层改写。
    """
    cancel_check = lambda: cancel.check(conversation_id, agent=_AGENT)  # noqa: E731

    # Lead 已收养会话为 agent=lead：按 pk 取（勿再按 llm_param 过滤，否则计划确认流 404）
    convo = Conversation.objects.get(pk=conversation_id)
    convo.status = Conversation.Status.EXECUTING
    convo.save(update_fields=["status", "updated_at"])

    # 若无既有 parse 结果（如直接从计划确认进入执行循环），先用最近 user 消息跑
    # 工具循环建立 module/params 上下文（供 vlm_vector 参照面解析 + 执行兜底），
    # 自足不依赖前置 parse
    if not prev_module:
        prev_module, prev_params = _establish_context(convo, steps, cancel_check)

    outbox.put(("plan", {
        "conversation_id": conversation_id,
        "plan": {"steps": steps},
    }))

    # 游标恢复：处理过的步骤不重跑、挂起中的确认复用原 confirm_id 续等
    state = execstate.get_exec(conversation_id, _AGENT) or {}
    done = set(state.get("done_indices") or [])
    pending = state.get("pending_confirm") or {}
    resume_step, resume_id = pending.get("step_index"), pending.get("confirm_id")

    def event_sink(ev, payload):
        """SSE 事件写 outbox；同步推进执行游标（trace/mark_done）。"""
        outbox.put((ev, payload))
        if ev == "agent_finished":
            execstate.mark_done(conversation_id, _AGENT, payload.get("index"))
        elif ev == "agent_trace":
            execstate.append_trace(conversation_id, _AGENT, payload.get("index"), payload)

    def confirm_factory(agent_name, step_index):
        """为每个步骤构造独立确认点 handler（并行时各自 create_confirm/续期）。"""
        rerun = [0]  # 该确认点用户提交修改建议的重跑轮次计数（前端「重跑中 · 第N轮」）
        def handler(question, options, content=None):
            confirm_id = resume_id if (step_index == resume_step and resume_id) else None
            if confirm_id is None:
                confirm_id = create_confirm(
                    conversation_id, agent_name, question, options, content=content)
            execstate.set_pending_confirm(conversation_id, _AGENT, confirm_id, step_index)
            outbox.put(("agent_confirm_request", {
                "confirm_id": confirm_id,
                "agent": agent_name,
                "question": question,
                "options": options,
                "content": content,
            }))
            # 确认挂起期续期游标，避免半死被接管（断开时心跳仍续，靠 cancel 兜底）
            answer = wait_answer(
                confirm_id, cancel_check=cancel_check,
                on_poll=lambda: execstate.touch_exec(conversation_id, _AGENT),
            )
            # 用户提交修改建议（feedback 非空）→ 子 agent（vlm_vector/planner）将带反馈重跑，
            # 即时下发 agent_rerun 让执行卡该步骤回到「重跑中 · 第N轮」，否则显示与后端不一致。
            if (answer.get("feedback") or "").strip():
                rerun[0] += 1
                event_sink("agent_rerun", {"index": step_index, "round": rerun[0]})
            execstate.clear_pending_confirm(conversation_id, _AGENT)
            return {"ok": bool(answer.get("approved")), "feedback": answer.get("feedback")}
        return handler

    ctx = {
        "conversation_id": conversation_id,
        "tif_path": tif_path,
        "tif_paths": tif_paths or [],
        "module": prev_module,
        "params": prev_params,
    }

    # ---- 委派步骤补齐保证：TIF 检测需求恒委派 planner+vlm_vector（对齐 _build_todo 语义，
    # ---- 与计划卡展示条一致）。LLM lead_decide 的 steps 可能只给参数提取等伪步骤、漏掉真实
    # ---- vlm_vector/planner 委派——若直接按提交 steps 跑，执行阶段不会有 vlm 勾画事件
    # ---- （LIVE 动态视图恒空）。仅当某 agent 步骤缺失时才补，不覆盖 LLM 已给步骤。
    # ---- 注意必须【前置】而非追加：`_run_parallel_delegation` 内部会再按 AGENT_DELEGATE_MAX_ROUNDS
    # ---- 截断，追加在末尾的保证步若 LLM 已排满真实 agent 步会被截掉 → vlm 仍不委派（LIVE 空）。
    if prev_module and tif_path:
        steps = _ensure_guaranteed_delegation(
            steps, prev_module, prev_params or {}, tif_path, message)

    out = _run_parallel_delegation(
        steps, ctx,
        cancel_check=cancel_check,
        event_sink=event_sink,
        confirm_factory=confirm_factory,
        skip_indices=done,
    )
    ctx["agent_trace"] = out.get("agent_trace") or ctx.get("agent_trace") or []

    # ---- Lead 直属审核-重跑循环（§12.4/§12.6）：委派完成后，若 module + TIF 已知，
    # ---- 进入可见的 review 环——反复建任务→感知→决策门，按意见推进重跑，直至 pass/
    # ---- 用户定夺（不再是建一个任务就 done，也不再依赖后台不可见的 Celery 子任务链）。
    module = prev_module or ctx.get("module")
    params = prev_params or {}
    if module and tif_path:
        from apps.agent.agents.lead.review_loop import run_lead_review_loop

        # 合并 planner 规划参数（优先执行参数），保证执行参数完整
        exec_params = dict(params)
        plan_params = {}
        refined_polygons = None
        for t in ctx.get("agent_trace") or []:
            if t.get("agent") == "planner" and isinstance(t.get("plan_params"), dict):
                plan_params = {**plan_params, **t["plan_params"]}
            # vlm_vector 从零勾画/精修的面 → params.refine_vector，让算法用上 VLM 画的区域
            if t.get("agent") == "vlm_vector" and t.get("refined_polygons"):
                refined_polygons = t["refined_polygons"]
        if plan_params:
            exec_params = {**exec_params, **plan_params}
        # vgt_des 按影像张数兜底切 algo（防直接调流绕过前端：2 张→runtask、1 张→indextask）
        if module == "vgt_des" and not exec_params.get("algo"):
            exec_params["algo"] = "runtask" if len(tif_paths or []) >= 2 else "indextask"
        if refined_polygons:
            exec_params["refine_vector"] = refined_polygons
            # 参照面已由 VLM 视觉提供，province 不再必需（算法优先用 refine_vector 覆写）
            exec_params.setdefault("province", _infer_default_province(module))
        elif not exec_params.get("province"):
            # 无 VLM 面：回填语义省份（单省参照库时"永定河→北京市"），否则算法缺参照必挂
            exec_params.setdefault("province", _infer_default_province(module))

        # 审核-重跑的用户定夺通道：复用 confirm.py 挂起-恢复，每轮新建 confirm_id
        # （不回用委派挂起的 resume_id——那是已答完的旧确认点）。content 标记 review，
        # 前端执行卡据此渲染「结果审核」步骤；反馈里可带『key=value』参数覆盖。
        def review_confirm_handler(question, options, content=None):
            confirm_id = create_confirm(
                conversation_id, _AGENT, question, options, content=content)
            execstate.set_pending_confirm(conversation_id, _AGENT, confirm_id, "review")
            outbox.put(("agent_confirm_request", {
                "confirm_id": confirm_id,
                "agent": "lead",
                "question": question,
                "options": options,
                "content": content,
            }))
            answer = wait_answer(
                confirm_id, cancel_check=cancel_check,
                on_poll=lambda: execstate.touch_exec(conversation_id, _AGENT),
            )
            execstate.clear_pending_confirm(conversation_id, _AGENT)
            return {"ok": bool(answer.get("approved")), "feedback": answer.get("feedback")}

        result = run_lead_review_loop(
            module, exec_params, tif_path, ctx,
            event_sink=event_sink,
            confirm_handler=review_confirm_handler,
            cancel_check=cancel_check,
        )
        if result.get("accepted_task_id"):
            task_id = result["accepted_task_id"]
            event_sink("lead_exec", {
                "agent": "lead", "task": "执行算法任务",
                "module": module, "task_id": task_id, "status": "accepted",
            })
            # 进程内内联报告（Lead 自有任务的可见兜底）：任务异步执行 → 有界等待结果 →
            # report agent 同步生成 → report_ready 事件。信号链对 _lead_owned 已跳过（ret）。
            if event_sink:
                _inline_report(task_id, event_sink, cancel_check=cancel_check)
        for d in result.get("degradations") or []:
            out.setdefault("degradations", []).append(d)

    # 最终 trace：游标保留全部（旧的已完成 + 本轮），按 index 升序
    final_state = execstate.get_exec(conversation_id, _AGENT)
    if final_state and final_state.get("trace"):
        final_trace = sorted(final_state["trace"], key=lambda t: t.get("index", -1))
    else:
        final_trace = ctx.get("agent_trace") or []

    convo.status = Conversation.Status.DONE
    convo.save(update_fields=["status", "updated_at"])
    execstate.finish_exec(conversation_id, _AGENT, "done")
    outbox.put(("done", {
        "conversation_id": conversation_id,
        "agent_trace": final_trace,
        # UX3 降级聚合：执行循环内任一步降级/跳过 → 随 done 下发前端渲染质量报告
        "degradations": out.get("degradations") or [],
    }))


class ConfirmViewSet(viewsets.ViewSet):
    """确认点上行：POST /api/v1/llm/confirm

    用户在确认弹窗作答后提交：body `confirm_id + approved + feedback`。
    写入 util/confirm.py 应答信箱，SSE 执行循环 wait_answer 轮询拿到后恢复子 agent。
    """

    serializer_class = ConfirmRequestSerializer

    def create(self, request):
        serializer = self.serializer_class(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        ok = answer_confirm(
            data["confirm_id"],
            approved=data.get("approved", True),
            feedback=data.get("feedback"),
        )
        if not ok:
            return Response(
                {"error": "确认点不存在或已过期，请重新执行", "status_code": status.HTTP_404_NOT_FOUND},
                status=status.HTTP_404_NOT_FOUND,
            )
        return Response({"ok": True})