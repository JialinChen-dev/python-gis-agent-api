# WorkflowTool 工作流工具方案（定稿）

> 状态：方案定稿 + **已实施（2026-08-19，docs/workflow-tool 分支，阶段 1~5 全部落地）**　|　日期：2026-08-19　|　关联：多智能体架构规划 §8 Lead 双循环编排 / §12 Lead 主 Agent 重构
>
> 实施落地对照：`apps/agent/workflow/`（states/nodes/compiler/journal/runtime/resume/`__init__` 注册表
> + 预注册 `leg_occupy_land_pipeline`）、`apps/agent/tools/workflow_tools.py`（start/query/resume 3 工具，
> allowed_agents=("lead",)）、`agents/lead/`（`_try_workflow` workflow 分支 + `_workflow_system_prompt` +
> executors 于 orchestrate.py）、`apps/api/v1/agent/`（StreamRequestSerializer.workflow_run_id +
> stream_views `_run_workflow_loop` workflow 模式）、`config/settings.py`（WORKFLOW_* 配置）、
> cleanup 挂靠 journal 清理、前端最小配合（api.js/store.js/AiChatNode）。详见 AGENTS.md「LLM 扩展：
> WorkflowTool 工作流工具」。

## 1. 背景与目标

现状 Lead 双循环编排（§8）的每次执行都依赖**模型驱动**：lead_decide → parse 工具循环 → 子 agent 委派
（每步独立工具循环）→ generate_unified_reply，且每步中间结果（trace/result）落 `ConversationMessage.data`
并注入后续对话上下文。对**固定流水线**场景（parse → 精修 → 规划 → 算法执行 → 审核）存在明显浪费：

- **编排决策开销**：每轮委派之间的 lead_decide / generate_unified_reply / 上下文重注入；
- **对话历史占用**：中间结果进消息表，多轮对话上下文持续膨胀；
- **重复执行无缓存**：改一个参数重跑，parse/plan 等步骤全量重算。

**WorkflowTool**（业界 tool-based workflow 模式，Anthropic Claude Agent SDK background tasks 同构）以
**一次 tool_use 进入主循环**：模型只做「启动决策」，编排在**代码层**确定性执行，中间结果存 runtime 变量与
磁盘 journal（**不进对话历史**），支持 `resume_from_run_id` 按**步骤哈希缓存**复用未改步骤。

### 1.1 设计决策（定稿）

1. 工具定义放 `apps/agent/tools/workflow_tools.py`（工具注册表既有模式）；
2. 执行链路**直接并入 SSE 异步**（复用现有 `/stream` outbox / confirm / cancel / execstate 基建）；
3. WorkflowTool 作为 **Lead 直属工具**（`allowed_agents=("lead",)`，lead agent 同步注册进 AGENTS 注册表）。

### 1.2 范围界定（v1）

- 节点链为**顺序链式**（覆盖本项目 parse→refine→plan→execute 固定流水线）；通用 DAG 并行留接口，不做；
- lead 建**最小集**（对话入口 + 工具装配 + workflow 分支），§12 决策-执行-感知主循环完整重构与 llm_param
  裁剪为**后续独立阶段**，llm_param 保留 `run_parse` 路径兼容，不与本次并存冲突。

## 2. 目标架构与分层

```
apps/agent/workflow/              # 新包：代码驱动编排引擎（与 agents/ 平级）
│                                  #   可调 tools/、util/、apps/foundation/、agents 注册表（get_agent）
├── __init__.py                   # WORKFLOWS 注册表 + register_workflow + workflow_catalog()（prompt 注入）
├── compiler.py                   # Workflow 描述校验 + 目录生成（v1 手写注册，结构预留模块 schema 编译）
├── nodes.py                      # 节点类型：AgentNode / TaskNode
├── runtime.py                    # 执行引擎（链式 + 变量域 + 事件/取消/确认 + 步骤哈希缓存）
├── journal.py                    # 磁盘 journal（state.json + 事件 jsonl + results/ + 清理）
├── resume.py                     # resume_from_run_id 恢复 + cache hit 判定
└── states.py                     # queued/running/awaiting_confirm/done/cancelled/failed

apps/agent/tools/workflow_tools.py   # 工具声明（薄壳，executor 构造注入，同 DelegateToAgentTool 模式）
apps/agent/agents/lead/              # lead agent 最小集（§12.1 架构目标的一部分，先建可跑骨架）
```

**分层合规**：runtime 需调 `delegate_to_agent_executor`（在 `agents/llm_param/orchestrate.py`），执行引擎
放 `workflow/` 而非 `tools/`；`tools/workflow_tools.py` 只放声明 + executor 注入（不违反「tools 禁反向
依赖 agents」）。

## 3. Workflow 描述与注册（compiler.py）

v1 **手写注册** + 结构预留（后续从模块 schema 编译），注册表 `WORKFLOWS` 与 AGENTS/TOOLS 同模式。

```python
# apps/agent/workflow/compiler.py（示意）
WORKFLOWS["leg_occupy_land_pipeline"] = {
    "id": "leg_occupy_land_pipeline",
    "name": "林地占用检测全流程",
    "description": "对话解析参数 → VLM 参照面精修 → 影像参数规划 → 算法执行 → 自动审核",  # 注入 Lead prompt
    "input_schema": {  # JSON Schema，模型据此生成 inputs
        "type": "object",
        "properties": {
            "province": {"type": "string"},
            "area_name": {"type": "string"},
            "requirement": {"type": "string"},
        },
    },
    "nodes": [
        {"id": "parse",   "type": "agent", "agent": "llm_param"},
        {"id": "refine",  "type": "agent", "agent": "vlm_vector", "if": "params.refine_enabled"},
        {"id": "plan",    "type": "agent", "agent": "planner"},
        {"id": "execute", "type": "task",  "module": "leg_occupy_land",
         "params": {"ref_agent": "parse", "refine_vector": {"ref_agent": "refine"}}},
    ],
}
```

- **变量域**：节点输出写入 `vars[node_id]`，下游节点用 `{ref_agent: node_id}` 引用；中间结果**不进对话历史**
  （核心收益）；算法执行时与 LLM 提取参数合并，规划值优先（复用 `merge_plan_params` 语义）。
- **v1 预注册 1 条端到端流水线**（leg_occupy_land，链路最全：parse+refine+planner+execute+review 闭环），
  验证通过后推广其余模块。

## 4. journal 设计（journal.py）

```
MEDIA_ROOT/workflow_journals/<run_id>/        # run_id=uuid4；防路径遍历
├── state.json       # {run_id, workflow_id, conversation_id, status, inputs(sanitized),
│                    #   steps:[{id, hash, status, cache_hit, result_ref}], pending_confirm, created_at}
├── events.jsonl     # 生命周期事件流（步骤级，冗余可审计）
└── results/<step_id>.json   # 每步结构化结果（面数/置信度/参数/task_id；渲染图不落盘）
```

- **缓存键 = 步骤哈希**：`sha256(json.dumps({agent, inputs, prompt_version}))`；resume 时 hash 相同且结果
  存在 → 直接复用（「没改过的 agent() 用 journal 结果」），发出 `cache_hit` 事件；
- **大对象不进 journal**：渲染图/base64 预览不落盘（现渲染，与 `_persist_sanitized` 剥离预览一致）；
- **安全**：inputs 落盘前 sanitize（tif 路径截断 basename）；resume 校验 `conversation_id` 一致防串用；
- **清理**：挂靠现有 `cleanup` 端点（`WORKFLOW_JOURNAL_TTL`，默认 604800 = 7 天）。

## 5. SSE 异步整合（执行载体，并入现有 /stream）

交互链路（一次 tool_use 进入主循环，执行走现有 SSE 通道，全部基建复用）：

```
① 用户消息 → Lead 工具循环：模型判定匹配已知编排 → 调 start_workflow(workflow_id, inputs)
   [工具同步返回 {run_id, conversation_id, status:"queued"}，journal 登记，轻量不阻塞]
② Lead 回复用户「已启动，正在执行…」（assistant 消息 data 含 run_id）
③ 前端识别 run_id → 调现有 POST /stream（StreamRequestSerializer 新增可选 workflow_run_id）
④ stream_views 检测 workflow_run_id → 走 workflow 模式：
   begin_exec（复用现有游标防重/接管）→ 后台线程 runtime.run() → outbox SSE 事件
⑤ 确认点：runtime 内每步 confirm_factory 复用 confirm.py + execstate pending 续期
⑥ 取消：每步 cancel.check(scope="loop")；resume：模型调 resume_workflow(run_id) 或前端重发 /stream
⑦ done 事件载荷扩展：{run_id, agent_trace, degradations, workflow_summary}
```

**SSE 事件协议**：复用 `agent_started / agent_finished / agent_trace`（前端进度条零改动），新增
`workflow_started`（首事件，带 run_id/steps 数）；`agent_finished` payload 扩展 `cache_hit` 标记。

## 6. 工具清单（tools/workflow_tools.py，allowed_agents=("lead",)）

| 工具 | 行为 |
|---|---|
| `start_workflow(workflow_id, inputs)` | 注册表白名单 + input_schema 校验 → journal 登记 → 返回 `{run_id, status:"queued"}` |
| `query_workflow(run_id)` | 读 journal/execstate 状态摘要（Lead 感知阶段用，风格同 QueryTaskTool） |
| `resume_workflow(run_id, inputs_override?)` | journal 恢复 + 步骤哈希缓存命中复用，返回排队状态 |

`cancel_workflow` 不加工具，复用现有 `POST /llm/cancel?scope=loop`。

## 7. lead agent 最小集（agents/lead/）

- `__init__.py`：`LeadAgent` 注册（`model=LEAD_MODEL` 回退 LLM_MODEL；`tool_names` = delegate_to_agent /
  execute_algorithm / query_task / http_request / request_user_confirm / start_workflow / query_workflow /
  resume_workflow——`tools/lead_tools.py` 已就绪直接装配）；
- `agent.py`：对话入口 `run(...)`，`run_tool_loop` 骨架 + workflow 分支（start_workflow 返回后生成含
  run_id 的 assistant 消息）；kb/direct 分支暂缓（沿用 llm_param 路径）；
- `prompts.py`：system prompt 注入 `workflow_catalog()`（workflow_id/描述/input_schema 精简版）；
- 注册接线：`agents/__init__.py` AGENT_CHOICES 加 `("lead","lead")`（validate_registry fail-fast 同步）；
  migration 0005（Conversation.agent choices）；`apps.py` ready() 已 import lead 无需改。

## 8. 改动文件清单

| 阶段 | 文件 | 改动 |
|---|---|---|
| 1 | `apps/agent/workflow/`（6 新文件） | 纯新增：states/nodes/compiler/journal/runtime/resume/`__init__` 注册表 |
| 2 | `apps/agent/tools/workflow_tools.py` | 新：3 工具声明 |
| 2 | `apps/agent/agents/lead/`（3 新文件） | 新：`__init__.py`/`agent.py`/`prompts.py`（rag.py 已存在） |
| 2 | `apps/agent/agents/__init__.py` | AGENT_CHOICES + `("lead","lead")` |
| 2 | `apps/agent/models.py` + migration 0005 | Conversation.agent choices 加 lead |
| 3 | `apps/api/v1/agent/serializers.py` | StreamRequestSerializer + `workflow_run_id`（可选） |
| 3 | `apps/api/v1/agent/stream_views.py` | workflow 模式分支 `_run_workflow_loop`（复用 outbox/confirm_factory/execstate 现有结构） |
| 3 | `config/settings.py` | `WORKFLOW_ENABLED` / `WORKFLOW_JOURNAL_ROOT` / `WORKFLOW_JOURNAL_TTL`(604800) / `WORKFLOW_CACHE_ENABLED`(true) / `LEAD_MODEL` / `LEAD_MAX_ROUNDS`(3) |
| 4 | `apps/api/v1/common/views.py` cleanup | 挂靠 journal 过期清理 |
| 4 | 前端最小配合 | `store.js`：assistant 消息 data 含 run_id → 自动调 `streamExecution`（复用现有 SSE 消费）；`api.js` 无需新端点 |
| 5 | 测试 | workflow 包单测 + stream workflow 模式集成测试 |
| 5 | 文档 | AGENTS.md「LLM 扩展：WorkflowTool 工作流工具」/ CLAUDE.md / 本文档 |

## 9. 测试与验证

- 单测（`config.test_settings` eager 模式）：journal 读写幂等；runtime 链式执行（mock 子 agent）；
  步骤哈希缓存命中/失效；resume 恢复（模拟中断后半程执行）；start_workflow 白名单拒绝；
- 回归：`python manage.py test apps --settings config.test_settings` 全量；
- 手工链路：对话 → Lead 调 start_workflow → 前端 /stream → workflow_started/step 事件 → 断连重连
  resume（cache hit 跳过）→ done。

## 10. 边界与风险

- start_workflow 返回后若前端未调 /stream，workflow 不执行（journal 已登记，可 resume 补跑）——返回载荷
  带 conversation_id 并提示前端；
- 模型伪造 workflow_id/inputs → 注册表白名单 + input_schema 双重校验拒绝；
- 大对象（渲染图）不落 journal（现渲染，与 preview/`_persist_sanitized` 一致）；
- LLM/Redis/DB 不可用全部优雅降级（runtime 异常 → 单步熔断 degraded，沿用 delegate_to_agent_executor
  语义）；`LlmCancelled` 不被吞。

## 11. 与既有方案的对比结论

| 维度 | 现有 Lead 双循环 | WorkflowTool |
|---|---|---|
| 编排驱动 | 模型驱动（每轮 lead_decide + 子 agent 工具循环 + 统一回复） | 代码驱动（一次 tool_use，中间代码层执行） |
| 中间结果去向 | 落 `ConversationMessage.data`，注入后续上下文 | 存 runtime 变量 + journal，不进对话历史 |
| 断连恢复 | execstate Redis 游标（TTL 30s 心跳，短时） | journal 磁盘持久化，`resume_from_run_id` 跨时间恢复 |
| 重复执行 | 每次全量重跑 | 未改步骤按哈希缓存复用（cache hit） |
| 适用场景 | 开放式多轮对话/动态决策 | 已知固定编排（本项目影像流水线极适合） |

**token 收益**：单次执行省编排决策开销（lead_decide/统一回复/上下文重注入）；多轮对话省历史占用（最大
长期收益）；重跑场景靠 journal 缓存近乎免费。WorkflowTool 是**补充而非替代**——开放式对话仍走 Lead
双循环，两者共存，由模型按场景选择（已知编排 → start_workflow；开放需求 → 双循环）。

## 12. 实施步骤（文件级顺序）

1. 阶段 1：`apps/agent/workflow/` 包（states → nodes → compiler → journal → runtime → resume → `__init__`
   注册表 + 预注册 leg_occupy_land_pipeline），提交 `feat(agent): 新增 workflow 执行引擎与 journal`；
2. 阶段 2：`tools/workflow_tools.py` + `agents/lead/`（`__init__`/`agent`/`prompts`）+ AGENT_CHOICES +
   migration 0005，提交 `feat(agent): 新增 Lead Agent 与 WorkflowTool 直属工具`；
3. 阶段 3：serializers/stream_views workflow 模式 + settings 配置，提交 `feat(agent): workflow 执行并入 SSE 异步通道`；
4. 阶段 4：cleanup 挂靠 journal 清理 + 前端最小配合，提交 `feat(agent): workflow journal 清理与前端 run_id 接续执行`；
5. 阶段 5：测试 + AGENTS.md/CLAUDE.md 同步，提交 `test(agent): workflow 单测与 SSE 集成测试` / `docs(agent): 同步 WorkflowTool 方案`；
6. 合并回 `main` 并删除分支。