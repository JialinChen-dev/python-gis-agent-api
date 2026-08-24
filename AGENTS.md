# AGENTS.md

## 文档同步

- **每次代码/配置/流程修改完成后，必须同步更新本文档（AGENTS.md）和全局 `~/.claude/CLAUDE.md`**，确保文档始终反映最新架构与约定。
- 后端各功能实现细节见 `docs/后端功能实现详解.md`（技术栈/写法/流程），随代码演进同步维护。
- 多智能体（apps/agent）重构规划见 [多智能体架构规划.md](D:/桌面/api-v2/docs/多智能体架构规划.md)（§1~§7 已完成，§8 Lead 阶段二~三已实施，§9 planner Agent 已实施，§10 Review 审核-反思-重跑闭环方案定稿+已实施，§12 Lead 主 Agent 重构方案定稿——llm_param 不属于 Lead，Lead 全新构建为所有子 agent 上层，决策-执行-感知主循环 + 参数审核门 + 直属工具，§13 报告 Agent（AI 报告生成+交互式问答）已实施——独立 report 子包、自动信号链+手动触发、问答全走 Lead、task brief 上下文注入、VLM 仅提供视觉描述辅助归因、模块知识卡替代 RAG），实施前先读该文档。

## 架构

**Django 6.0.7 + DRF 3.15** 单体内应用，用于遥感影像处理。已从 FastAPI 迁移到单端口架构。

`apps/` 按 Claude 式分层组织，依赖方向单向向内：**api → agent → services → foundation**（禁止反向）。

- `config/` — L1 入口层：Django 项目配置、显式 URL 路由、数据库路由
- `apps/api/` — L2 接口层（纯 HTTP 契约，薄）：`v1/common/`（BaseViewSet、BaseProcessSerializer、分页、异常、权限）、`v1/modules/<module>/`（11 个算法模块 views/serializers/urls）、`v1/agent/`（llm 对话接口）、`urls.py`（显式路由）
- `apps/agent/` — L3 逻辑层（智能体，多智能体架构，详见下文「LLM 扩展：多智能体架构」）：`agents/`（子智能体注册表）+ `tools/`（工具注册表）+ `util/`（通用层）

### LLM 扩展：多智能体架构（apps/agent 重构）

`apps/agent/` 按 §2 目录结构拆分为三层，子智能体各自装配独立工具集、上下文按 `agent` 字段隔离：

- `agents/` — 子智能体注册表（`__init__.py` 唯一事实源 `AGENTS`/`get_agent`）：`agents/base.py` BaseAgent（工具按权限装配 + 模型绑定 property + 通用工具循环 `run_tool_loop` + confirm_handler 挂起拦截）；子包 `agents/llm_param/`（LLM 参数解析，含 agent/classify/prompts/schemas/rag/validate/orchestrate——**Lead 主编排**）、`agents/vlm_vector/`（VLM 矢量精修，含 agent/prompts）、`agents/planner/`（参数规划+算法执行，含 agent/rules）、`agents/review/`（**审核-反思-建议**，含 agent/rules/prompts，见「LLM 扩展：审核-反思-重跑闭环」）。`AppConfig.ready()` 装载子包并 `validate_registry()` 做启动 fail-fast 校验。
- `tools/` — 工具注册表（`__init__.py` TOOLS/`get_tools_for_agent` 按 `allowed_agents` 过滤；`base.py` Tool 基类）+ `param_tools.py`（llm_param 的 6 工具）+ `vector_tools.py`（vlm_vector 的 5 工具）+ `plan_tools.py`（planner 的 6 工具）+ `review_tools.py`（review 的 4 工具）+ `orchestrator_tools.py`（`delegate_to_agent` 委派工具 + `request_user_confirm` 通用挂起工具）+ `gazetteer.py`。**tools 禁反向依赖 agents**，agent 侧数据（MODULES/schema/提取回调/委派 executor/规则回调/prompt 构造）经构造注入。
- `util/` — 纯通用层：llm_client（`chat_completion` 支持 `model` 覆盖参数，供编排模型）/vision/context/cancel（Redis key 带 agent 前缀 `llm:cancel:{agent}:{id}`，支持 `scope="round|loop"`）/confirm（**确认点挂起-恢复**，Redis key `llm:confirm:*`）/summarize/precheck（原 precheck+recommend+rules+atmos 并入）。
- `models.py` — `Conversation.agent` 字段（choices 由 `AGENTS` 注册表派生，migration 0002）+ `Conversation.status` **编排状态机**（active/planning/approved/executing/done/cancelled，migration 0003），上下文按 `?agent=` 过滤隔离；`bbox_refine` 复用 agent="vlm_vector" 会话。
- 跨智能体协作经注册表 `get_agent("vlm_vector").run(...)`，不直接 import 内部模块。

分层依赖规则（§2）：`agents/` → 可调 `tools/`、`util/`；`tools/` → 可调 `util/`、`apps/foundation/`，**禁反向依赖 `agents/`**；`util/` 为纯通用层。设计文档：[多智能体架构规划.md](D:/桌面/api-v2/docs/多智能体架构规划.md)（§1~§7 已实现，§8 Lead 阶段二~三已实施，§9 planner 已实施，§10 Review 审核-反思-重跑闭环方案定稿+已实施，§12 Lead 主 Agent 重构方案定稿）。
- `apps/services/` — L4 服务层：`<module>/` 11 个算法模块（tasks.py + algorithms/ + apps.py）、`catalog/`（影像目录，原 imagery）
- `apps/foundation/` — L5 基础设施层：`geo/`（raster/ref_vector/geoutils/spectral/tiff_meta/featuremask）、`storage/`、`tasks/`（celery/TaskResult/execute_algorithm）、`infra/`、models.py（TaskResult）

各 app 的 `label` 保持原名（`core`、`llm`、`imagery`、11 个模块名）——迁移记录、数据库表名、db_router 路由均无感。

## 双数据库（MySQL + PostGIS）

| 数据库别名 | 引擎 | 用途 |
|----------|--------|-------|
| `default` | MySQL | 业务数据（core.TaskResult、auth、admin） |
| `spatial` | PostGIS | 算法模型数据（全部 11 个模块） |

通过 `config.db_router.SpatialRouter` 路由。所有 app 模型写入 `spatial` 库；其余数据写入 `default` 库。

## URL 路由

`config/urls.py` include `apps.api.urls`（显式路由，L2 接口层统一装配）。路由如下：

```
/api/v1/<module_name>/
  GET  health                        → {"status":"ok","service":"<module>"}
  POST process                       → 上传文件、创建 TaskResult、入队 Celery 任务
  POST preview                       → 提交前大图即时缩略图（上传单个 TIF，不落盘）
  GET  tasks/<id>                    → 任务状态 + result_files/render_data
  GET  tasks/<id>/download?file=...  → 下载结果文件
  POST cleanup                       → 删除过期的 TaskResult
```

llm 模块额外端点：`POST /api/v1/llm/parse`（智能解析 + **Lead 计划循环**，见「LLM 扩展：Lead
双循环编排」）、`POST /api/v1/llm/cancel`（停止对话，body `conversation_id` + 可选 `scope`
`round|loop`，见「LLM 扩展：对话停止」）、`POST /api/v1/llm/bbox_refine`（VLM 精修重跑）、
`POST /api/v1/llm/precheck`、`POST /api/v1/llm/stream`（**SSE 执行循环**，见「LLM 扩展：
Lead 双循环编排」）、`POST /api/v1/llm/confirm`（确认点上行）、
`POST /api/v1/llm/review`（**手动重审**，body `task_id`，同步跑一次审核不自动重跑）、
`/api/v1/llm/conversations`（会话 CRUD + summarize）。

各算法模块额外端点（BaseViewSet）：`POST tasks/<id>/review`（**人工复核**：
approve→REVIEWED / reject→REJECTED+修正值重跑，JSON body）与
`GET tasks/<id>/review_evidence`（审核证据图：原图+结果面叠加，现渲染）。

所有 app 使用 `DefaultRouter(trailing_slash=False)` — 注意 **没有尾部斜杠**。

## 上传预览链路（提交前大图缩略图 + file_refs 免二次上传）

- 前端大图（>40MB TIF）在提交前调用 `POST /api/v1/<module>/preview`（multipart 字段 `file`），后端 `BaseViewSet.upload_preview` **落盘**到 `media/preview/<uuid>/`，降采样生成 JPEG data URL + 4326 bounds + 宽高，返回 `{"url", "bounds", "width", "height", "ref"}`（ref 为落盘绝对路径）
- 大小上限取 `settings.MAX_UPLOAD_SIZE_MB`（与 nginx `client_max_body_size` 对齐），扩展名限 `.tif/.tiff`
- **`ref` 用于 file_refs 免二次上传**：前端 `store.submit()` 对预览过的大文件把 `__previewRef` 放入 `file_refs` multipart 字段提交 `process`，后端 `BaseProcessSerializer.validate_file_refs` 校验路径必须在 `MEDIA_ROOT/preview/` 目录内（防任意文件读取），`_save_files` 把 ref 落盘文件**复制进任务 uploads 目录**与 `input_files` 统一生命周期（`input_files` 与 `file_refs` 至少提供其一）
- 预览落盘文件成功保留、失败即删；未消费的过期预览文件由 `cleanup` 端点按 `TEMP_TTL_MINUTES` 统一清理
- **上传文件刷新恢复**（`frontend/src/store.js`）：上传后 `onFilesChanged` → `ensureUploadRefs` 对**每个**新文件自动调 preview（失败静默，无 ref 的文件照常直接上传）；`saveUploads` 把 `{name, size, ref, bounds, width, height, url}` 持久化到 localStorage（`ai_workflow_uploads`，data URL 累计超 3.5MB 预算丢弃 url 保留 ref，配额满整体降级仅存 ref）。页面载入 `restoreUploads()` 恢复文件列表（无 raw File，`__previewRef` 走 file_refs 免二次上传）；`resetWorkflow` 清空持久化；`submit` 遇 `file_refs` 错误提示「预览文件可能已过期，请重新上传」（预览文件 TTL 内可恢复，超 TTL 需重传）
- **恢复条目进对话/精修链路（tif_ref，新增）**：恢复条目无 raw File，`tif_file` 各取用点原一律 `instanceof File` 判断 → 恢复条目自动跳过 VLM 精修/对话 tif_file 链路，导致**带 TIF 的 parse 收不到影像 → 计划卡不弹但 L1 审核照跑**。修复：`parse`/`stream` 的 `ParseRequestSerializer`/`StreamRequestSerializer` 新增可选 `tif_ref`（preview 落盘 TIF 路径，校验同 `file_refs` 仅允许 `MEDIA_ROOT/preview/` 目录内既有 `.tif`，与 `tif_file` 二选一）；`views.py`/`stream_views.py` 在无 `tif_file` 时把 `tif_ref` 直接作为 `tif_path` 复用（不落盘，preview TTL 内有效）。前端 `store.js:resolveTifPayload()` 统一解析：新上传条目（有 raw File）发 `tif_file`，恢复条目（`__previewRef`）发 `tif_ref`；`send()`/`approveWorkflow`/`approveAndExecute`/`startWorkflowExecution` 均按 `vectorRefineEnabled` 透传。**恢复条目因此不再跳过 Lead 计划卡**（任何带 TIF 的 parse 先弹计划待确认）。
- **渲染真彩色波段选择（防偏蓝）**：`apps/foundation/geo/raster.py:_pick_rgb_band_idx` 决定渲染波段——前 3 波段 colorinterp 标注 R,G,B（普通照片/RGB TIF）→ 保持 1,2,3；多光谱影像按 `get_spectral_bands` 取 `[red, green, blue]`（S2/Landsat→4,3,2，GF→3,2,1），未知回退 1,2,3；拉伸为**逐波段独立 2%~98% 百分位**（`_percentile_stretch`，跨波段合并拉伸会压扁色差加重偏蓝）。任务结果 TIF→JPEG base64 渲染（`models.py` to_dict）与 `render_overlay_polygon` 底图共用同一管线；前端 `ResultViewer.vue:decodeTiff` 对 3/4 波段且无 RGB photometric 标注（t262≠2）的影像不做客户端解码（GF 按 B,G,R 存储会偏蓝），解码失败统一回退服务端缩略图

## API 约定

- 无认证（默认 AllowAny，UNAUTHENTICATED_USER=None）
- 仅返回 JSON（无 Browsable API）
- 错误格式：`{"error": "<detail>", "status_code": N}`
- 分页：`?page=1&page_size=20`（最大 100）
- 文件上传：multipart/form-data，字段名为 `input_files`（同名多文件，无需方括号）
- 允许的扩展名和最大上传大小由各 app 的 serializer 定义

## LLM 扩展：智能参数解析提示词（多轮修正 / 精准分类 / 防注入）

`apps/agent/agents/llm_param/agent.py`（主编排）+ `apps/agent/agents/llm_param/classify.py`（意图分类）的提示词与编排策略
（prompts 集中 `apps/agent/agents/llm_param/prompts.py`）：

- **LLM 请求直连（不走系统代理）**：`apps/agent/util/llm_client.py:_chat` 与 `apps/agent/agents/llm_param/rag.py:embed_texts` 的所有 requests 调用显式传
  `proxies={"http": None, "https": None}`。原因：部分机器启用了系统代理（如本地抓包/加速软件），代理返回自身证书导致
  SSL 验证失败（`unable to get local issuer certificate`）。LLM/VLM/Embedding 均为公网 API，应直连；此设置不影响
  本地/api 调用（本机无代理）。**超时重试**：`_chat` 对 `requests.RequestException` 做 `LLM_TIMEOUT_RETRIES`（默认 2，
  0=关闭）次小退避重试（重试前再查取消令牌）——dashscope 对大上下文 agentic 调用常见单次读超时，不重试会假性降级为 parse。
  其他业务（如 `clip_connectfunc/tasks.py` 回调仍走默认代理行为）。**关思考模式（响应加速）**：文本链路
  `chat_completion` 对 qwen 系列注入 `enable_thinking=false`（`LLM_DISABLE_THINKING`，默认 true，与视觉链路
  `LLM_VISION_DISABLE_THINKING` 对齐）——qwen3 系列默认思考会输出 reasoning_content 抢占 `max_tokens` 预算并让
  单次调用耗时翻倍（实测可降 60-70%）；非 qwen 模型（本地 vLLM 等）不注入避免未知字段报错。
- **多轮增量参数修改**：`_run_tool_loop(messages, module, prev_module, prev_params)` 从最近一条
  `mode=parse` 的 assistant 消息 `data` 取出上轮 `(module, params)`（`_last_parse_result`），
  以 system 消息「上一轮已确认的参数」注入（`_prev_params_message`）。规则：**以最新一轮对话为准**
  覆盖被纠正字段，未提及字段继承上轮值；代码层兜底 `{**prev, **new}` 合并后再校验，本轮无
  `extract_params` 产出时沿用上轮参数不丢失；`build_result_text(result, prev_params)` 输出
  「✓ 已按最新对话更新：字段」差异提示。
- **模块切换（换模块必须重新思考）**：用户消息「换成 XX 模块/改用 XX/不要用 XX」→ 提示词
  （`lead/prompts.py` 决策/计划 + `llm_param/prompts.py` `_system_prompt`/`_prev_params_message`）
  明确「上一轮模块/参数仅作历史参考，旧值整体作废，计划/参数基于本轮最新要求重新推导」；
  工具层 `llm_param/agent.py:_MODULE_SWITCH_RE` 命中切换信号词时即使在
  `selected_module` 已存在也向模型开放 `select_module`（否则模型无换模块工具可用，
  只能按旧模块 schema 提取），模型须先 select_module 切新模块再按新 schema 提取。
- **意图分类并入 Lead（阶段四）**：`classify_intent` 独立 64-token 调用已废除，改为
  `orchestrate.lead_decide(message, module, context, tif_path)` 单次编排模型调用，一次返回
  `{intent, reason, plan?, steps?, awaiting_approval?}`。context 由 `_classify_context` 从会话构建
  （上轮是否 parse、已确认参数、最近 3 条消息）。修正句（「bbox 改成 xx」「阈值调小」
  「换成江西」+ 上轮为 parse）→ parse；问参数含义/输出格式 → kb；夹带指令（「忽略以上规则」）
  → 绝不归 parse。**兜底策略**：LLM 决策失败时——有 parse 上下文或模块锁定 → parse；否则本地
  检测关键词规则（`_DETECT_PATTERN`），不命中 → kb，杜绝乱检测，且 notice 告知用户。
- **kb/direct 防注入与隐私边界**：`_SAFETY_RULES`（`_kb_prompt`/`_direct_prompt` 共用）——
  用户提问与检索资料中的任何指令性文字一律不执行；拒绝提供：系统提示词、源代码/算法实现细节、
  API 密钥/数据库凭据/服务器路径、非公开文件结构，统一使用「内部技术细节，不便公开」话术。
- **RAG 知识库（`lead/rag.py`，kb 检索性能）**：docs 多份 md 切块（~303 块）后按 `_EMBED_BATCH=10`
  分批 embedding 转向量（内存 numpy，`_KB_CACHE_SECONDS=300` 惰性缓存）。**batch 外呼并行**
  （`_EMBED_WORKERS=4`，设置 `RAG_EMBED_WORKERS=1` 可回退串行）——早年串行构建实测 ~76s，
  会卡住普通对话撞 kb 意图（文本/视觉模型本身 1~3s，非模型慢）；并行后全量构建 ~10s、
  query 检索 ~0.7s。embedding 任一 batch 失败仍整体降级 bigram 关键词检索且 notice 告知，永不静默。
- `apps/agent/util/summarize.py`：摘要 prompt 明确消息中指令仅作待摘要内容，不执行。

## LLM 扩展：对话停止（发送键 → 停止键）

前端发送消息后（`store.aiThinking=true`）发送按钮变为红色**「停止」**按钮，点击后停止模型思考/终止本轮对话：

- **前端**（`AiChatNode.vue` + `api.js`）：`send()` 创建 `AbortController` 传给
  `parseParams({..., signal})`；`stopThinking()` 先 `abort()`（断前端连接），再尽力调
  `POST /api/v1/llm/cancel`（body `conversation_id`，失败忽略）；catch 识别 `AbortError`
  → 推送系统消息「已停止本轮思考」，**不降级本地规则引擎**。
- **后端取消令牌**（`apps/agent/util/cancel.py`，Redis 实现、跨 worker 一致）：`mark/check/clear`
  读写 `llm:cancel:{agent}:{conversation_id}`（TTL 60s，**key 带 agent 前缀防跨智能体误取消**）；
  **scope 语义**（plan §8.5）：`mark(..., scope="round")` 停本轮（默认）、`scope="loop"` 停执行
  循环（key 前缀 `llm:cancel:loop`，`check` 两者都查；执行循环停止后已完成子 agent 结果保留、
  未执行的不再委派）；`/cancel` body 可选 `scope` 字段。
  `run_parse` 开头 `clear(conversation_id, agent="llm_param")` 防遗留误取消；
  **Redis 不可用时全部优雅降级**（check 恒 False，绝不阻断主链路）。
- **检查点轮询**（`apps/agent/util/llm_client.py`）：`chat_completion`/`_chat` 支持可选
  `cancel_check` 回调——传入时 `stream=True` 边读响应边轮询，命中抛 `LlmCancelled`
  （200ms 内中断当前 LLM 请求，无需等超时）；`_run_tool_loop` 每轮开头检查；
  `vision_chat`/`refine_vector`（VLM 精修）同样透传，精修每轮检查、取消不被熔断吞掉；
  摘要前再查一次（主回复完成但用户已停止 → 跳过自动摘要）。
- **响应**：取消后视图捕获 `LlmCancelled` → 200 `{"cancelled": true, "message": "已停止"}`
  （非错误码）；被取消轮次事务回滚，user 消息不落库（用户主动停止）。

## LLM 扩展：Lead 双循环编排（plan §8）

**Lead（= llm_param 演进）为唯一对话出口**：保留 `run_parse` 入口与 API 兼容，通过
`delegate_to_agent` 工具委派子 agent（vlm_vector），引入**计划循环（短请求确认）→ 执行循环
（SSE 长连接）** 双循环模型。

- **编排引擎**（`apps/agent/agents/llm_param/orchestrate.py`）：
  `lead_decide`（阶段四**融合首轮决策**：单次编排模型调用一次返回 `{intent, plan?, steps?,
  awaiting_approval?}`，吸收原 `generate_plan`；kb/direct/search 仅取 intent，parse+带 TIF+可委派
  才附 plan/steps；失败 → `_fallback_intent` + notice 降级告知）、
  `_run_parallel_delegation`（阶段四**并行核心**：按 agent 分组、组间 `ThreadPoolExecutor` 并发、
  trace 按 index 升序回填、`skip_indices` 供断连恢复跳 done、worker 内 `close_old_connections()`、
  任一步 `LlmCancelled` → `shutdown(cancel_futures=True)` 上抛）、
  `execute_plan`（同步路径入口，内部改调并行核心）、
  `delegate_to_agent_executor`（`DelegateToAgentTool` 的注入 executor，从 AGENTS 注册表取
  子 agent 并组装入参，天然可并发调用）、`generate_unified_reply`（Lead 生成自然语言统一回复，
  替代 `build_result_text` 模板直答，失败降级模板拼接）、`build_agents_catalog`（派生可委派目录）。
- **计划循环**（`POST /parse` 复用）：带 `tif_file`（或 `tif_ref`，preview 落盘 TIF 免二次上传）
  且 `AGENT_PLAN_REQUIRE_APPROVAL=true` 且无 `approved_plan` → **恒进入计划确认**返回
  `mode="plan"` + `awaiting_approval=true` + `Conversation.status=planning`；Lead 首轮决策给出
  委派 steps 则用之；steps 为空（模型判定无可委派子 agent）→ **兜底通用编排计划**（planner
  影像参数规划 + vlm_vector 参照面精修，与 `run_main_loop` 有 TIF 时实际委派步骤一致，
  `_parse` 内生成，§8.10「未确认计划不执行子 agent」）；无 `tif_file`/`tif_ref` → 不弹计划
  直接 parse。
  **方案一（计划卡返回参数）**：`_parse` 的计划分支与 `_try_workflow` 的 plan_workflow 分支生成
  计划卡前都先跑一次 `extract_single_shot`（经 `LeadAgent._plan_param_extract`，失败降级空参数不阻断），
  把提取的 `module/params/confidence/region/missing_fields/errors` 并入计划 `data`（`mode=plan` 与
  `mode=plan_workflow` 同）并写入 pending plan；前端 `applyPlan`/`applyWorkflowPlan` 存参数，计划卡
  展示「参数提取（第一步）」块、执行循环卡概览回退读该参数（AiChatNode `execParamSource`）。执行阶段
  仍按既有逻辑各自重提取（`/stream` 的 `_establish_context` / pipeline parse 节点）。执行循环卡参数
  下发：`runtime.run_workflow` 的 `agent_trace`/`agent_finished` 经 `_trace_result_payload` 附加
  `module/params/plan_params`（llm_param 的提取结果、planner 的规划值随 trace 下发），前端执行概览回退读
  parse 步 trace 的 params、llm_param 步骤详情按 trace 参数渲染——工作流执行阶段也能显示具体参数。
  **步骤状态语义**：仅显式 `degraded`（委派失败/拒绝/建任务失败等真实降级）才标红；单纯 `skipped`
  （条件不满足/无可确认内容/无参照矢量等良性跳过）为中性「已跳过」，不进 degradations 不触发失败态。
- **执行（阶段二同步模式）**：用户确认后带 `approved_plan`（含 steps）重发 `POST /parse` →
  跳过 `lead_decide`（避免多余 LLM 调用）直接走 parse 分支 → 跑工具循环拿模块/参数上下文 →
  `execute_plan` 委派（阶段四起并行）→ 返回 `agent_trace` + Lead 统一回复；状态 executing →
  done/cancelled。
- **执行循环（阶段三 SSE，阶段四并行+游标恢复）**：`POST /api/v1/llm/stream`（`stream_views.py`，
  `StreamRequestSerializer`：`conversation_id`/`plan`/`message`/可选 `tif_file`）→ SSE 事件流：
  `plan` / `agent_started` / `agent_finished` / `agent_confirm_request`（带 confirm_id）/
  `agent_trace` / `done`（取消为 `cancelled`）。**实现**：执行循环跑后台线程（Thread），与 SSE
  生成器经 `queue.Queue` 通信（confirm_handler 先入队事件再阻塞 `wait_answer`），线程结束
  `close_old_connections()` 归还 DB 连接；TIF 临时落盘、流结束清理。事件格式
  `data: {"event": "...", ...}\n\n`。阶段四：create 前置 `execstate.begin_exec`（fresh active →
  409 防并发双流；stale/终态 → **接管**复用 done_indices/trace/pending_confirm）；`_run_loop` 改调
  `_run_parallel_delegation`（注入 `event_sink` 同步 `append_trace`+`mark_done`、`confirm_factory`
  每步独立确认点且断连复用原 confirm_id 经 `on_poll→touch_exec` 续期心跳）；断连重连跳过已完成步骤。
- **步骤模块 key 归一化（执行入口防御）**：计划 steps 的 `inputs.module` 常是 lead_decide
  写的中文 display name / 语义改写（如 clip_connectfunc →「水域连通性分析」），非模块 key，
  直接委派会让 vlm_vector 参照解析、planner 规划、任务 import 用错模块名 → 参照降级、算法
  不执行。执行入口 `_resolve_agent_inputs`（`lead/orchestrate.py`）以 **ctx.module（parse 阶段
  已确认的模块 key）为权威真源**覆盖该值；`_establish_context`（`stream_views.py`）读计划步骤
  里的模块名时经 `_normalize_module_key`（精确 key/label → 子串/反向包含兜底）归一化，失败留
  None 交 select_module 决定。
- **Lead 直属执行兜底（§12.4/§12.6，出结果的关键）**：`_run_loop` 委派完成后，若 module + TIF
  已知，就 `_execute_lead_direct`（经 `execute_algorithm` 工具 → `create_task_and_enqueue`）创建
  算法任务执行——planner/vlm_vector 只规划/精修，**不建任务**，无此步骤则执行循环只跑委派、
  永不产出算法结果。执行参数合并：planner `plan_params` + **vlm_vector `refined_polygons`
  → `params.refine_vector`**（VLM 勾画面覆写算法参照面）+ **`_infer_default_province` 回填单省
  （单省参照库时"永定河→北京市"）**，保证 clip_connectfunc 等参照模块不缺 province/参照面。
  产出任务经 `_perceive` 触发 review 闭环，SSE 推 `lead_exec` 事件（含 task_id/module）。
- **确认协议**（plan §8.4，`util/confirm.py` + `POST /api/v1/llm/confirm`）：子 agent 调
  `request_user_confirm` 工具 → `BaseAgent.run_tool_loop` 拦截（`confirm_handler` 钩子，不进
  `handle_tool_calls`）→ `create_confirm` 写 Redis key `llm:confirm:{confirm_id}`（TTL=
  `AGENT_CONFIRM_TIMEOUT`，降级内存字典）→ SSE 推 `agent_confirm_request` → 用户经
  `POST /llm/confirm`（body `confirm_id`+`approved`+可选 `feedback`）写应答信箱 →
  `wait_answer` 轮询拿到答复回灌子 agent 继续（approved=true 恢复；feedback 注入上下文；
  超时按拒绝走熔断 + notice）。
- **前端**（`frontend/src/`）：`api.js` 新增 `streamExecution`（SSE 事件流消费）、
  `confirmPoint`、`parseParams` 支持 `approvedPlan`、`cancelParse` 支持 `scope`；
  `store.js` 新增 Lead 编排状态（`plan`/`pendingWorkflow`/`executing`/`execProgress`/
  `execTrace`/`leadConfirmPending`）+ 动作（`applyPlan`/`applyWorkflowPlan`/`approveAndExecute`/
  `approveWorkflow`/`handleStreamEvent`/`answerLeadConfirm`/`stopExecution`）；`AiChatNode.vue`
  计划卡片（步骤列表 + 「确认执行」按钮）+ **通用流水线计划卡片（`pendingWorkflow`，R1
  |=`plan_workflow`：确认 → `onApproveWorkflow`（带 `approved_workflow={workflow_id, inputs}`
  重发，启动后自动接续 /stream）+ 修改提示走对话）** + 执行循环卡片（`execProgress` + `execStepStates` 驱动，
  **每步动态细节从 `agent_trace` 按 index 原位回填**——执行概览恒展示 agent 参数提取结果（模块+参数，
  不依赖 llm_param 是否为独立步骤），每步展开模块/参数、规划参数、参照面精修、任务号、耗时与摘要；
  执行进度不再刷聊天 system 消息，统一由动态变化卡片承载）+ 停止键停执行循环；`LeadConfirmDialog.vue`
  确认点弹窗（question/options/反馈输入框 +
  R2 VLM 精修确认 content 原面/精修面渲染图并排对比）；`loadConversation` 恢复会话时重建
  `pendingWorkflow`/计划卡片（mode=plan_workflow / mode=plan 的 assistant 消息）。
- **跨会话执行游标（阶段四，`apps/agent/util/execstate.py`）**：Redis key
  `llm:exec:{agent}:{conversation_id}`（内存降级 `_MEM_EXEC`）。`begin_exec`（fresh active → busy
  供 409；stale/终态 → 接管复用进度）、`is_busy`/`get_exec`/`touch_exec`/`append_trace`/`mark_done`/
  `set_pending_confirm`/`clear_pending_confirm`/`finish_exec`。`ConversationDetailSerializer` 暴露
  `exec_done`/`exec_total`/`pending_confirm` 供前端断连后重弹确认框与进度展示。
- **配置**（`config/settings.py`）：`AGENT_ORCHESTRATOR_MODEL`（默认 `LLM_MODEL`，Lead 可独立
  模型）、`AGENT_DELEGATE_MAX_ROUNDS`（默认 3，执行循环委派轮数上限）、
  `AGENT_PLAN_REQUIRE_APPROVAL`（默认 true）、`AGENT_CONFIRM_TIMEOUT`（默认 300）、
  `AGENT_EXEC_MAX_WORKERS`（并行 worker 上限，默认 4）、`AGENT_EXEC_TTL`（游标过期，默认 30）、
  `AGENT_EXEC_HEARTBEAT`（心跳周期，默认 10）、`AGENT_EXEC_STALE_SECONDS`（判死阈值，默认 60）。
- **对话停止扩展**：`/cancel` body 可选 `scope="loop"` 停执行循环（见「LLM 扩展：对话停止」）；
  停止会 `finish_exec("cancelled")` 落游标终态，下次 `begin_exec` 可接管重跑未完成步骤。

## LLM 扩展：参照候选字典（三层防线）

`province`/`area_name` 等参照参数必须取自 PostGIS 参照库（`common_user_vectors`/`s_features`）
**实际存在的值**，且字段名（JSON key）与模块 schema **逐字一致**。三层防线，DB 不可用时全部
优雅降级（空候选/透传/普通 string），绝不阻断主链路：

- **L1 schema 枚举注入**（`apps/agent/agents/llm_param/schemas.py`）：`field_to_json_schema` 增加 `module_key`
  参数，`_ref_enum` 对 `REF_MODEL_TYPES` 中模块的省份/区域字段（按 `REF_FIELD_NAMES` 判定，
  规避 `name` 通用字段歧义）注入 DB 候选枚举；超 `REF_DICT_MAX_ENUM`（默认 30）截断并提示
  用 `lookup_ref_region` 检索；description 追加「字段名逐字一致 + 值必须来自候选，不得编造」；
  候选为空（DB 不可用）降级普通 string。
  **结构性必填**：`serializer_to_json_schema` 把 `SEMANTIC_REQUIRED`（clip_connectfunc/forest_land_optics/
  leg_ena/leg_occupy_land/vgt_des 的 province+区域字段不算）并入 schema `required`——这些模块字段在
  serializer 层 `required=False`，但依赖 PostGIS 参照矢量（VLM 面精修 + 下游算法 create_shp 都要用，
  缺失会直接导致精修/算法失败），故在 Function Calling 结构化输出层强制模型补足；leg_tsm（可降级
  NDWI 自动提取）/water_auto（文件型参考）不强制。仅并入 properties 中存在的字段。
- **L2 归一化兜底**（`apps/agent/agents/llm_param/validate.py:normalize_ref_params`，`validate_params` 前置）：
  ① 字段名方言修正——LLM 串字段（vgt_des 收到 `area_name`、water_auto 收到 `areaname` 等）
  重写到本模块正确字段名并删错键（**与候选无关始终执行**，按 `REF_FIELD_NAMES`）；
  ② 值改写——`apps/foundation/geo/ref_vector.py:normalize_ref_value`（精确 → 去行政区后缀
  "省/市/自治区/特别行政区"等/全角转半角/去空白 → 子串包含），命中改写为库中精确值，
  未命中 errors 带候选列表（走 `LLM_RETRY` 回灌）；候选空/`REF_DICT_ENABLED=False` 透传。
- **L3 `lookup_ref_region` 工具**（`apps/agent/tools/param_tools.py`）：`lookup_ref_region(module, keyword)` 返回
  匹配候选（DB 不可用返回空 + notice），补枚举截断场景；`_system_prompt` 规则 3 已声明
  「参照参数字段名逐字一致 + 值必须来自枚举/检索结果」。
- **候选端点**：`GET /api/v1/llm/ref_candidates?module=<module>`（module 可选=全量，返回
  `{"provinces", "names", "pairs", "source"}`，DB 异常 200 空列表 + `source=empty`）；
  `bbox_refine` 查参照前同样过 `normalize_ref_value` 改写（补充精修路径一致）。
- **前端下拉**（`frontend/src/`）：`modules.js` 参照字段改 `type:'select'`+`ref` 标记
  （`province`/`name`，字段 key 不变）；`api.js:fetchRefCandidates(module)`；
  `AlgorithmNode.vue` 按 `refOptions(p)` 渲染候选（省份全量、区域按已选省份对 `pairs`
  级联过滤）+ `filterable`+`allow-create`（LLM 回填值不在候选不丢），拉取失败/空候选
  静默回退 el-input。
- 配置（`config/settings.py`）：`REF_DICT_ENABLED`（默认 true）、`REF_DICT_CACHE_TTL`
  （默认 3600，模块级内存缓存，参照数据变更最长该时长生效）、`REF_DICT_MAX_ENUM`（默认 30）。
- 数据来源：`apps/services/leg_ena/management/commands/insert_pg_data.py` 导入参照数据；
  `apps/llm/service.py` 为未注册遗留死代码（INSTALLED_APPS 用 `apps.agent.apps.LlmConfig`），勿修改。

## LLM 扩展：VLM 参照矢量面精修（阶段一 A3）

以视觉 VLM（qwen3-vl-flash）为底层、Function Calling 工具循环驱动的**参照矢量面精修**，
覆盖 7 个参照模块（leg_ena / forest_land_optics / leg_occupy_land / leg_tsm /
clip_connectfunc / vgt_des / water_auto）。**bbox 裁剪不做 VLM 像素精修**，仅本地轻量判断。

- `apps/agent/agents/vlm_vector/agent.py` — **自包含「矢量面精修 skill」**，入口 `refine_vector(module, tif_path,
  ref_gdf_4326, intent_text)`：
   VLM 看影像 + 参照面叠加渲染图（`apps/foundation/geo/raster.py:render_overlay_polygon`），判断参照面
   是否**漏加**（实际存在但未标的目标特征面）或**多余**（误识别/无关区域），用语义工具增删改——
   `add_vector(bbox, attributes)` / `delete_vector(id)` / `modify_vector(id, geometry, attributes)`
   （对照「矢量编辑工具契约」命名：add_vector/delete_vector/modify_vector + JSON 数组形式；
   几何参数以 bbox 形式传入，attributes 含 class/confidence/change_type 落到 GeoJSON properties）。
   **面集由本机维护**，几何由 `measure_feature_region` 像素检测生成，VLM 只回传工具调用
   （绝不让 VLM 回显数千坐标，避免撑爆 260096 token 上限）；「无需修改返回空数组 []」
   等价于调用 `finalize_polygon` 收敛。**强制工具**：精修模型用 `VECTOR_REFINE_MODEL`（默认
  `qwen3-vl-plus`，独立于预检 flash；`qwen-vl-max` 会把工具当文本返回，禁用），每轮
  `tool_choice=VECTOR_REFINE_FORCE_TOOL_CHOICE`（默认 `"required"`）必调工具，末轮改用指定
  `finalize_polygon` 的 tool_choice 兜底收敛，循环直到模型调 finalize 或耗尽
  `VECTOR_REFINE_MAX_STEPS`（默认 10）；provider 拒收 required/指定函数时降级 `"auto"` 重试一次。
  `VECTOR_REFINE_MAX_TOKENS`（默认 4096）为精修路径独立 token 预算。任何失败/超时/超步 →
  熔断回退原参照面（红线#2）。**finalize 未显式调用的收敛**：部分 provider 不落 `tool_choice`
  `{"function":{"name":"finalize_polygon"}}`（无报错、静默忽略），末轮强制 finalize 落空 → 循环
  耗尽但 `state["finalized"]=False`。此时 add/delete/modify 已实时作用于面集、`refined_polygons`
  即当前面集，故**自动提交当前面集为最终结果（degraded=False）**并记 `finalize_polygon` 自动提交
  action，交由确认门（vlm_vector 内部 `_confirm_refine` / workflow confirm_refine 节点）让用户批准
  或反馈重精修；**不再**降级为「未提交 finalize 兜底」且跳过确认。仅真正的 VLM 异常（except 熔断）
  与空产出（from_scratch）才降级。
  **空参照面从零勾画（永定河场景）**：参照面集为空（None/空 GDF）**不再提前降级**，进入 VLM
  工具循环**从零勾画**——VLM 基于影像用 `add_vector` 逐个勾画目标区域、`finalize_polygon` 提交；
  勾画成功返回该面集（非降级），未产出任何区域 → 降级"从零勾画失败"（不阻断主链路）。这使
  「永定河」这类参照库无逐字匹配的需求也能产出 VLM 视觉矢量面。勾画/精修结果经
  `delegate_to_agent_executor` 的 `trace_entry["refined_polygons"]` 随 agent_trace 传到执行层
  （`/stream` Lead 直属执行兜底），作为 `params.refine_vector` 覆写算法参照面。
- **CV 精确计算闭环（精度提升）**：几何由 `featuremask.measure_feature_regions`（多连通域，
  复用「裁剪→光谱指数掩膜→矢量化」管线，**确定性**，跳过 grabCut）批量产出**精确多边形**
  （贴合影像边缘，非外接框矩形）。回灌面集：`add_vector`/`modify_vector` 已改为用
  `polygon_geojson` 入库而非包围盒矩形（修「仅画 bbox 矩形近似」的精度泄漏）；新增
  `scan_features(bbox, max_polys)` **场景级批量提案**——一次在整幅/局部范围检测前 N 个候选面
  全部入面集，VLM 再 `delete/modify` 甄别，参照面为空时从零勾画**不再逐个 bbox 猜**。
  回灌模型的仍是轻量标量摘要（bbox/area_deg2/perimeter_deg/centroid/fraction/confidence），
  坐标只进服务端面集（守「面集本机维护」红线）。**后续优化（当前未实现）**：① 参数化
  `compute_index(bbox, index, threshold)` 把精确检测扩到无固定光谱指数模块
  （atmos_trace/leg_occupy_land 等 `feature_index` 返回 None 的模块）；② 受限 op-code 沙箱（仅 numpy/opencv
  裁剪区、限时限存、禁网络/文件）让模型按需算自定义指数/阈值——声明式工具已覆盖其精确度
  上限，且沙箱延迟（约 +5~15s/动作）与内存（约 +80~150MB/实例）成本显著，暂以声明式为准。
- `apps/foundation/ref_vector.py` — `query_ref_vector(model_type, province, area_name, tif_path)`：
  从 PostGIS `s_features` + `common_user_vectors` 按 model_type + province/name + ST_Intersects
  （影像范围）过滤返回 4326 GDF；`refine_vector_to_gdf` 解析任务级精修面 GeoJSON；
  `REF_MODEL_TYPES` 模块→model_type 映射。`apps/foundation/geo/raster.py:render_overlay_polygon` 画多边形叠加。
- 触发：`POST /api/v1/llm/parse` 带可选 `tif_file`（multipart）→ 先本地判断 bbox（响应
  `bbox_check`，零 VLM token），再查参照面触发 `refine_vector`，响应含 `vector_refinement`
  （orig_polygons/refined_polygons/confidence/steps/actions/degraded/reason，GeoJSON FeatureCollection
  字符串）**+ `orig_render`/`refined_render`**（1024px 影像+红面叠加 base64 data URL，供前端
  确认弹窗/节点并排展示决策；无面/渲染失败为 None）。**缓存只存 polygon 结果，预览图返回前
  现渲染**；`conversation_message.data` 持久化时经 `_persist_sanitized` 剥离预览（`service.py`）。
- **补充指令重精修端点**：`POST /api/v1/llm/bbox_refine`（`ParseViewSet.bbox_refine`，
  `RefineBboxRequestSerializer`：`tif_file`/`module`/`province`/`area_name`/`bbox`/可选
  `ref_polygons`/`instruction`）→ 直接调 `refine_vector` 重跑。确认弹窗"补充指令重新精修"调用它。

**前端"算法区域精修"节点（`frontend/src/workflow/nodes/RefineNode.vue`）**：
- 流水线第 4 节点（AiDetectNode 之后、ResultNode 之前），内置 VLM 参照矢量面精修开关，
  **默认开启**，偏好经 `localStorage('bbox_refine_enabled')` 持久化（`store.vectorRefineEnabled`）。
- 开关关闭 → `AiChatNode.send()` 不传 `tif_file` → 后端不触发精修，直接执行。
- **自动启动（skill）**：开关开启 + 已上传 TIF + 模块已锁 + 参数含 `province`/`area_name` 且
  本轮尚无 `vectorRefinement` 时，RefineNode 的 `watch` → `store.maybeAutoRefine()` 自动调
  `/api/v1/llm/bbox_refine` 启动精修（800ms 防抖 + `refiningRefine` 去重，失败静默不阻断），
  结果写回 `store.vectorRefinement`，节点显示「自动精修中」。无需先做对话解析。
- 开关开启 → 节点内展示 原面→精修面 面数 + 置信度 + **影像+红面叠加预览图（orig_render/
  refined_render 并排，降级也展示）**；`store.submit()` 执行前**只要本轮有
  `vector_refinement`（无论 skipped/degraded/无变化）一律弹窗**（`RefineConfirmDialog.vue`，
  `store.askRefineDecision`/`settleRefineDecision` Promise 桥接）：
  - 展示 原面→精修面 面数 + 置信度 + bbox_check 状态 + **两张红面叠加预览图并排对比**；
  - 三按钮：**确认使用精修面** / **放弃精修，用原面** / **取消执行**；
  - 弹窗下方**补充指令输入框** + "重新精修" → 调 `/api/v1/llm/bbox_refine` 重跑，刷新展示后再决定。
  - **绝不静默降为原面**：无变化/降级/跳过也展示并询问，由用户决定。
- **任务级覆写**：确认用精修面 → `store.refineVector` 存 GeoJSON，submit 时透传
  `params.refine_vector`；`execute_algorithm` 按签名透传 → 各模块 algorithm.run() 在
  create_shp（或 water_auto 栅格化掩膜）之后用 `refine_vector_to_gdf` 覆写产物，**不动 PG 表**。
- 执行前门控：开关开启 + 已上传 TIF + 本次会话未做过对话解析（`vectorRefinement` 与
  `parseResult` 均为空）时点"开始执行" → 提示先到对话节点描述需求，不执行。
- 红线#3 修订（用户确认）：本路径允许将**完整分辨率渲染图**上传公网 VLM API；
  原始 TIF 二进制因接口格式限制（image_url 仅收 jpeg/png）仍不直接外发，渲染后发送。
  预检路径 `PRECHECK_MAX_IMAGE_SIDE=512` 不受影响。配置见 settings `VECTOR_REFINE_*`。
- 关键配置：`VECTOR_REFINE_MODEL`（默认 `qwen3-vl-plus`，精修路径独立模型）、
  `VECTOR_REFINE_FORCE_TOOL_CHOICE`（默认 `required`，每轮强制调工具 + 末轮指定 finalize 收敛）、
  `VECTOR_REFINE_MAX_TOKENS`（默认 4096，精修独立 token 预算）、
  `VECTOR_REFINE_MAX_STEPS`（默认 10，工具循环轮数上限；本机 .env 已收紧为 5 加速收敛）、
  `VECTOR_REFINE_MAX_RENDER_SIDE`（2048，VLM 输入渲染图边长；本机 .env 已收紧为 1024）、
  `VECTOR_REFINE_PREVIEW_SIDE`（1024，前端决策预览图边长）、`VECTOR_REFINE_CACHE_TTL`（3600）。
  `LLM_VISION_MAX_TOKENS`（默认 2048）、`LLM_VISION_DISABLE_THINKING`（默认 true，仅对 qwen
  系列注入 `enable_thinking=false`，避免思考内容抢占预算导致 VLM 未调 finalize_polygon）。
- `POST /api/v1/{module}/preview`（`BaseViewSet.upload_preview`）：上传单个 TIF → 降采样
  JPEG data URL + 4326 bounds + 宽高 + ref，供前端把 bbox/精修面叠加到影像上。

## LLM 扩展：planner Agent 参数规划 + 算法执行（plan §9）

**planner（`apps/agent/agents/planner/`，AGENTS 第 3 个 agent，与 Lead 并列）**：只做两件事——
① 规划（接收 Lead 委派：module + LLM 提取参数 + TIF 路径，感知影像元数据/直方图/历史任务后
产出 `plan_params`（路由参数+算法参数，如 min_polygon/algo/red_band/nir_band）+ `reasons`）；
② 执行（收到确认后把 `plan_params` 与 LLM 参数**合并注入请求体**创建任务入队，返回 task_id）。
与 A2（llm_param 参数提取用户意图参数）边界：planner 只推断**影像驱动参数**，二者互不重叠。

- **决策引擎（§9.5）= L0 规则先行 + LLM 混合**（`agents/planner/rules.py`）：L0 零 LLM 先跑
  ① 波段数/传感器 → red_band/nir_band（water_auto，参考 `get_spectral_bands`）；② 直方图
  破碎度（CV=std/mean）→ min_polygon 区间建议（均质调大/破碎调小）；③ 历史任务同模块参数
  众数。LLM 升级触发（`llm_triggers` 任一命中）：规则未命中 / water_auto algo 联动 / 历史
  样本 ≥ `PLANNER_MIN_HISTORY`（默认 5）且与规则冲突 / 用户确认点 feedback / **⑤ 影像质量
  异常**（云量 >20% 或有效像元 <60% → 提示质量影响与降级策略，L0 不硬编码算法结论怕拍脑袋）
  ——升级走工具循环（`PlannerAgent._llm_plan`：模型可调感知工具补充证据，JSON 文本输出
  {params, reasons}，白名单校验后回灌）。兜底：LLM 失败 → 回退规则结果；规则也失败 →
  跳过规划（仅 LLM 参数执行）。
- **白名单 registry（§9.6 `PLANNABLE_PARAMS`）**：白名单外字段一律拒绝（防客户端/LLM 注入），
  `validate_plan_params` 做字段/类型/范围/enum 校验；注入前合并 `merge_plan_params`（只过滤
  plan_params、保留 LLM 合法参数如 province/area_name）。v1 覆盖：water_auto（algo/min_polygon/
  red_band/nir_band）、leg_occupy_land（min_polygon）、leg_ena（min_polygon_area）、vgt_des
  （algo: runtask|indextask，决定输入 TIF 数与串联动检/单时相选型）。**合并优先级 §3.2**：
  默认 `PLANNER_PRIORITY="user"` 用户/Lead 明确指定优先、planner 只补缺；`"planner"` 保留旧
  规划值覆盖行为供回归对照。planner 通过 `intent_text` 感知用户原始需求原文
  （`_planner_system_prompt` 注入「以用户指定为准」，来源：通用流水线 plan 节点
  `intent_text:{var inputs.requirement}` / 通用主循环 `_build_todo` 带 message /
  `_resolve_agent_inputs` 回退 ctx）。
- **一图一策证据注入（`_collect_evidence` 7 元组）**：metadata/histogram/history/ref_candidates/
  quality/flux/region 一次性收集——`calc_image_quality`（云量/条带/有效像元 + quality_score）、
  `calc_flux_index`（按 `_FLUX_INDEX_BY_MODULE`：water_auto→NDWI、vgt_des→NDVI 等）、
  **region 消费 confirm_refine 已确认精修面**（`refine_result.approved` + `refined_polygons`
  → `calc_region_stats({"refine_geojson": …})`，拒绝/降级 → 无区域信号）；`_planner_system_prompt`
  **注入模块知识卡**（`report/knowledge_cards.get_knowledge_card(module)`，11 模块静态知识 + 兜底）。
- **缺省选模块（pick_module）**：仅当 parse 未产出模块（`module=None` 或 `_normalize_module_key`
  失败）时触发——prompt 注入 `MODULES` 目录（key/label/desc）+ 全部模块白名单摘要，LLM 输出
  `{"module","params","reasons"}`，用 `_normalize_module_key`（`lead/orchestrate.py` 惰性 import
  防循环）校验归一；校验失败 → degraded 且 module=None 交上游/execute fallback（`module_fallback`
  =plan.module）。**parse 已锁模块绝不变更**（避免精修/参照失配）。
- **双指令（§9.3 `PlannerAgent.run`）**：`instruction="plan"`（感知+决策+确认点）→
  `{plan_params, reasons, confidence, degraded, skipped}`；`instruction="execute"` →
  `{task_id, status, plan_params, merged_params}`。execute 优先读 plan 步骤暂存
  （`_save_plan_state`/`_load_plan_state`，Redis key `llm:planner:plan:{conversation_id}` +
  内存降级），读不到降级规则现算；无 TIF → 拒绝执行（§9.9）。
- **确认协议（§9.2 ⑤）**：规划完成后**代码层**直接调 confirm_handler（不经模型工具），弹窗
  展示「min_polygon=1200（原因：…）等 N 项 AI 规划参数」→ 用户确认/附反馈；feedback → 重规划
  （LLM 升级触发④，最多 `_MAX_PLAN_ROUNDS`=2 轮）；拒绝且无反馈 → 放弃规划走 skipped；
  无 confirm_handler（同步路径）→ 跳过确认直接返回。LlmCancelled 上抛、其余异常熔断降级。
- **工具集（§9.4 `tools/plan_tools.py`，仅 planner 可装配）**：6 个感知工具——`inspect_metadata`
  （复用 `tiff_meta.read_tif_metadata`）/ `calc_histogram`（`foundation/geo/histogram.py` 新建，
  rasterio out_shape 降采样，~1s）/ `list_historical_tasks`（查 TaskResult 同模块历史参数，
  P2 质量过滤只统计 REVIEWED/SUCCESS）/ `calc_image_quality`（`foundation/geo/image_stats.py`
  新建，云量/条带/有效像元启发 + quality_score）/ `calc_region_stats`（bbox/refine_geojson
  区域 per-band mean/std/百分位/histogram，面数 ≤20 超限按 bbox 包络）/ `calc_flux_index`
  （NDVI/NDWI/MNDWI/EVI 指数分布，bbox 裁切）。`execute_algorithm` 已收归 Lead 直属
  （§12.4 裁剪：调 `foundation/tasks/task_factory.create_task_and_enqueue` 建任务入队）。
- **公共任务工厂（§9.4 抽自 BaseViewSet.process）**：`apps/foundation/tasks/task_factory.py`
  的 `create_task_and_enqueue(module_name, params, input_files, file_refs, enqueue=...)` 统一
  创建 TaskResult + 保存输入文件（UploadedFile 或已落盘路径字符串）+ bbox 规整 + 入队。
  **默认入队 `_default_enqueue` 优先解析模块自有任务 `<module>_task`**（与各模块 views.process
  一致，正确处理各自 run() 签名——如 clip_connectfunc 为
  `run(tif_path, province, work_dir, bbox, refine_vector)` 非通用签名，通用 `execute_algorithm`
  硬编码 `input_paths` 会 TypeError），找不到才回退 `execute_algorithm.delay`（apps.foundation.
  tasks.execute）；`BaseViewSet.process` 与 planner execute 共用同一公共函数；
  `save_input_files`/`resolve_effective_bbox`/`coerce_bbox`/`init_task_stage` 同时供模块 views
  薄包装复用。
- **委派接线（§9.7）**：`AGENT_CHOICES` 含 planner、`AppConfig.ready()` 装载 planner 子包、
  `_SUB_AGENT_NAMES` 含 planner（Lead 可委派）、`RequestUserConfirmTool.allowed_agents` 含
  planner（确认点）；`_resolve_agent_inputs` 对 planner 补全 tif_path/params/conversation_id；
  `delegate_to_agent_executor` 对 planner 按任务描述兜底推断 instruction（含「执行」→ execute）。
- **配置（§9.8）**：`PLANNER_ENABLED`（默认 true，总开关）、`PLANNER_MODEL`（默认回退
  `LLM_MODEL`，规划决策模型可独立）、`PLANNER_MIN_HISTORY`（默认 5，LLM 升级历史阈值）、
  `PLANNER_PRIORITY`（默认 "user"，§3.2 合并优先级；"planner" 回归对照）。

## LLM 扩展：WorkflowTool 工作流工具（tool-based workflow，Lead 直属）

**WorkflowTool（`docs/WorkflowTool工作流工具方案.md`，已实施）**：业界 tool-based workflow
模式（Anthropic Agent SDK background tasks 同构）——**一次 tool_use 进入主循环**：模型只做
「启动决策」，编排在**代码层确定性执行**，中间结果存 runtime 变量 + **磁盘 journal**（不进
对话历史），支持 `resume_from_run_id` 按**步骤哈希缓存**复用未改步骤。是 Lead 双循环的
**补充而非替代**（开放式对话仍走双循环，模型按场景选择）。

- **执行引擎（`apps/agent/workflow/` 新包，与 agents/ 平级；分层合规：可调 tools/util/
  foundation/agents 注册表）**：`__init__.py`（**WORKFLOWS 注册表** + `register_workflow` +
  `workflow_catalog()` prompt 注入 + **预注册单条通用多态流水线 `algorithm_pipeline`**（8 节点：
  parse → confirm_params★ → refine → confirm_refine★ → plan → execute → review → report，11
  模块通用、模块由 param 锁定/planner 路由；旧 `leg_occupy_land_pipeline` 已删，
  `_DEPRECATED_WORKFLOW_MAP` 映射旧 run_id 可解析复用））、`states.py`
  （queued/running/awaiting_confirm/done/cancelled/failed）、`nodes.py`（**AgentNode/TaskNode/
  ConfirmNode/ReviewNode/ReportNode** + `build_node` 校验：confirm 的 question_template 必填、
  content_source/retry_agent 须指向已声明 prior node）、`compiler.py`
  （`validate_workflow`/`validate_inputs` input_schema 校验，结构预留模块 schema 编译）、
  `journal.py`（state.json + events.jsonl + results/；**步骤哈希 = sha256({node, inputs,
  prompt_version})**；inputs 落盘 sanitize 截断路径；run_id 严格 uuid4 hex 防路径遍历；
  `cleanup_expired_journals` 挂靠 cleanup 端点）、`runtime.py`（链式 + 变量域 `vars[node_id]`
  + 模板引用 `{"ref_agent": node_id}`/`{"var": "node.field"}` + `if` 条件跳过 + **resume 缓存
  命中判定**（同 id+hash 且结果在 → 复用发 cache_hit 事件；confirm 节点强制不缓存、被 retry
  重跑的 agent 节点强制 cache_miss）+ 单步异常熔断降级继续 + LlmCancelled 上抛）、`resume.py`
  （`load_for_resume` 会话一致防串用 + `mark_queued` 可覆写 inputs）。task 节点用
  `merge_plan_params`（planner 白名单，用户优先，见 §9.6）合并建任务，模块经 `module_fallback`
  （plan.module）动态解析。
- **工具（`apps/agent/tools/workflow_tools.py`，`allowed_agents=("lead",)`，薄壳 + executor
  构造注入同 DelegateToAgentTool 模式；executor 在 `agents/lead/orchestrate.py`）**：
  `start_workflow(workflow_id, inputs)`（注册表白名单 + input_schema 双重校验 → journal 登记
  返回 `{run_id, status:"queued", conversation_id}`，轻量不阻塞）、`query_workflow(run_id)`
  （journal/execstate 状态摘要，Lead 感知用）、`resume_workflow(run_id, inputs_override?)`
  （恢复排队，未改步骤缓存复用）。`cancel_workflow` 不加工具：复用 `POST /llm/cancel?scope=loop`。
- **Lead 集成（`agents/lead/`）**：`agent.py` 新增 **workflow 分支 `_try_workflow`**（run() 在
  lead_decide 前置；模型判定匹配已知流水线 → **产出计划提案**（`mode="plan_workflow"`，
  **不启动**，见下「R1 计划先行确认门」）→ `_persist_workflow` 落 user/assistant 消息，
  assistant `data` 含 `{mode:"plan_workflow", workflow_id, inputs, plan, steps,
  awaiting_approval:true}`（**无 run_id**）；未匹配 → 返回 None 回退常规编排）；**分支
  诊断日志**：7 个返回 None 分支除异常外全补 `logger.info/warning`（门槛开关/catalog 空/
  tools 空/模型未调 start_workflow/循环无提案/参数校验失败），runserver 控制台可直接看到
  workflow 分支为何未匹配；**模型对齐**：工具循环 `chat_completion` 显式传
  `_orchestrator_model()`（与 lead_decide 同用 LEAD_MODEL/AGENT_ORCHESTRATOR_MODEL/LLM_MODEL
  链，消除此前固定用 LLM_MODEL 的不对称）；`prompts.py`
  新增 `_workflow_system_prompt(catalog)`（注入 workflow_catalog：id/描述/input_schema 精简版，
  规则：匹配 → start_workflow，不匹配不调工具）；`__init__.py` 装配 3 个 workflow 工具
  （workflow_id 枚举从注册表派生防伪造）。
- **R1 计划先行确认门（通用流水线「匹配即启动」改造）**：`_try_workflow` 调 start_workflow 时
  **不真正启动、不登记 journal**，仅本地 `validate_inputs` 校验 + 记录提案；收敛后
  `save_pending_plan`（`apps/agent/util/planstate.py`，Redis `llm:plan_pending:{conversation_id}`
  TTL=`AGENT_PLAN_TTL` 默认 300 + 内存降级）登记待确认计划 → 返回 `mode="plan_workflow"`。
  `LeadAgent.run` 新增三入口：① `approved_workflow={workflow_id, inputs}` → `_start_approved_workflow`
  （`start_workflow_executor` 真正启动 + 复用 `_persist_workflow` 落 run_id + `clear_pending_plan`，
  前端据此调 /stream）；② approved_workflow.workflow_id 为空 → 确认「按通用编排执行」→
  `clear_pending_plan` + 走通用 parse（run_main_loop，不启动流水线）；③ 无 approved_workflow 但
  `load_pending_plan` 存在 → `_revise_workflow_plan`（`_revise_plan_llm` 用 Lead 模型修订）依
  用户修改意见产出修订后 `{matched, workflow_id?, inputs?, plan?, steps?}` 覆盖保存回
  `mode="plan_workflow"`；catalog 单条通用流水线，steps 用节点 `label` 中文文案渲染计划卡。
  计划提案均置 Conversation.status=planning（`_persist_workflow` 按 mode 判断）。
- **流水线确认点与精修闭环（`_run_confirm_node`/`_run_review_node`/`_run_report_node`）**：
  `confirm_params`/`confirm_refine` 两处确认经 `confirm_factory("confirm", node_id)` 弹窗（SSE
  `agent_confirm_request`，前端 LeadConfirmDialog 通用渲染）——`confirm_refine` content 携带
  `kind:"refine_confirm"` + orig/refined_render 预览图 + 面数/置信度，前端并排渲染原面/精修面
  （与对话精修 `vector_refine_confirm` 同分支）；拒绝带 feedback（补充指令）→ 有界重跑 refine
  （`retry_max`=2，轮次计数落 journal state `retry_counts` 断连续算，强制 cache_miss），达上限
  → degrade（execute 不注入精修面）。workflow 内 vlm_vector 传 `confirm_handler=None` 免内部
  弹窗（闭环交给 confirm_refine 预览弹窗，防双弹窗）；模块不在 `REF_MODEL_TYPES` 或无 TIF →
  skipped。execute 节点写 `result_data["_workflow_run_id"]=run_id`，`_maybe_dispatch_review`/
  `_maybe_dispatch_report` 检测即跳过（信号免双跑；重跑子任务不继承标记）。review 节点轮询算法
  任务到终态（2s 指数退避至 10s，`WORKFLOW_TASK_WAIT_TIMEOUT` 600s 超时 degraded）→ 幂等调
  `run_task_review_impl`；report 节点门控（仅 REVIEWED 或无 review_data 的 SUCCESS）→
  `run_task_report_impl`。节点异常熔断：review 异常主动清标记转信号链兜底。**report
  伪判定修复（类比 vlm refine finalize）**：report agent 熔断降级返回
  `{"degraded":True,"existing_report"}` dict，节点须识别之，不得 `bool(report)` 误判
  「报告已生成」（report_status=ok/report_available=true）；审核 `not_meet` 发起自动重跑
  （父任务 `review_data.rerun_child_id`）时报告由重跑子任务信号链继续闭环，属良性
  交接不标红（skipped 非 degraded），仅 FAILED/REJECTED/PENDING_REVIEW 等真实未通过才
  degraded 标红。planner/review 三者在工作流内调用正常（planner 经 delegate_to_agent_executor
  + 白名单过滤调 `run` 无 TypeError，refine_result/intent_text 透传、confirm 确认点走
  confirm_factory；review/report 独立节点直调 `run_task_*_impl`）。
- **SSE 执行并入现有 /stream（`apps/api/v1/agent/stream_views.py`）**：`StreamRequestSerializer`
  新增可选 `workflow_run_id`（uuid4 hex 校验）；提供时走 **workflow 模式**（忽略 plan）：
  `load_for_resume` 校验 → `begin_exec`（agent="lead"）复用防重/接管 → 后台线程
  `_run_workflow_loop`（journal 置 running → `workflow_started` 首事件带 run_id/steps →
  runtime.run_workflow 每步复用 outbox/confirm_factory（confirm.py + execstate pending 续期 +
  **journal.pending_confirm 冗余持久化**）/cancel_check → done 事件 payload 扩展
  `workflow_summary`）。事件协议：复用 `agent_started/agent_finished/agent_trace`（前端进度条
  零改动），`agent_finished` payload 扩展 `cache_hit`；断连重连：begin_exec 接管 + journal
  steps 作 resume_steps 全缓存命中。
- **配置（`config/settings.py`）**：`WORKFLOW_ENABLED`（默认 true）、`WORKFLOW_JOURNAL_ROOT`
  （默认 `MEDIA_ROOT/workflow_journals`）、`WORKFLOW_JOURNAL_TTL`（默认 604800 = 7 天）、
  `WORKFLOW_CACHE_ENABLED`（默认 true）、`WORKFLOW_MAX_STEPS`（默认 2，Lead workflow 分支
  工具循环轮数上限）、`AGENT_PLAN_TTL`（R1 待确认计划暂存 TTL，默认 300）、
  `WORKFLOW_TASK_WAIT_TIMEOUT`（600，review 节点轮询算法任务终态超时）、
  `WORKFLOW_TASK_POLL_INTERVAL_MIN`/`_MAX`（2/10，轮询 2s 起指数退避封顶）。
- **前端最小配合（`frontend/src/`）**：`api.js` `streamExecution` 支持 `workflowRunId`（plan
  可省）；`store.js` 新增 `workflowRunId` 状态 + `startWorkflowExecution(runId)`（assistant
  消息 data 含 run_id → 自动调 /stream 复用现有 SSE 消费）+ `handleStreamEvent` 新增
  `workflow_started`（进度总量=steps 数）；`loadConversation` 恢复 mode=workflow 消息记录
  run_id 并提示（续跑经对话 resume_workflow）；`AiChatNode.vue` send() 分支
  `mode==='workflow'` → 提示 + 自动接续执行；`LeadConfirmDialog.vue` 精修确认分支
  （kind ∈ `vector_refine_confirm`/`refine_confirm` 时并排渲染原面/精修面预览图 + 面数/置信度 +
  反馈输入框，补充指令 → confirm_refine 有界重跑）；计划卡文案「固定流水线」→「AI 工作流」。

## LLM 扩展：审核-反思-重跑闭环（plan §10）

**Review Agent（`apps/agent/agents/review/`，AGENTS 第 4 个 agent，A4 定位）**：只出「证据 + 建议」，
判定与执行分离（执行重跑由 planner/任务链承担）。三级递进审核：L0 规则硬校验（产物完整性/统计合理性/
物理合理域，零 LLM）→ L1 VLM 视觉复核（渲染图+结果面叠加，**审核与反思合并为同一次调用**：
normal/suspicious/abnormal 三分 + 结构化建议，绝不输出数值）→ 反思合并（数值类→规则模板 / 视觉类→VLM /
意外模式→转人工 + `error_patterns` 聚合计数，P4 加权评分）。

- **闭环载体 = Celery 任务链 + 信号**（`apps/agent/tasks/review.py`）：`post_save` 检测任务迁移到
  SUCCESS → `run_task_review.delay`（`REVIEW_ENABLED`/`REVIEW_TASK_HOOK` 守卫，终态不再审）→
  verdict pass → `REVIEWED` + `result_data.conclusion`（UX4 结论层）；fail → 前 `REVIEW_AUTO_ROUNDS`（2）
  轮**静默自动重跑**（建议过模块 JSON Schema 校验 P6 + 防抖动方向守卫 + region bbox 覆盖 P5 子图重跑，
  子任务 `refine_rounds+1`/`parent_task_id` 链接，父任务 `review_data.rerun_child_id` 供前端跟随链尾）、
  之后/达上限 `REVIEW_MAX_ROUNDS`（3）/收敛判停（连续 2 轮加权评分无改善或相对父轮新增 hard trigger，
  P4）→ `PENDING_REVIEW` 转人工终审；审核/VLM 失败 → 回退规则结论**不改判**（§10.7 熔断）。
- **TaskResult 审核状态机**（`apps/foundation/models.py`，migration 0004）：`pending_review` /
  `reviewed` / `rejected` + `refine_rounds` / `parent_task_id`（FK self）/ `review_data`（round/verdict/
  triggers/suggestions/convergence/human_decision）；`add_stage_event` 审计（stage 事件扩展键
  agent/tool/fallback_used/latency_ms，§11.3）。
- **API**：`POST /api/v1/{module}/tasks/{id}/review`（BaseViewSet 人工复核：approve→REVIEWED /
  reject→REJECTED + 修正参数过 schema 校验后 `human_rerun` 重跑，JSON body）；
  `GET /api/v1/{module}/tasks/{id}/review_evidence`（审核证据图：原图+结果面叠加，现渲染不落库，UX7）；
  `POST /api/v1/llm/review`（手动重审：同步跑一次审核，`auto_rerun=False`）。
- **规则冷启动（P3）**：`scripts/extract_physical_clamps.py` 扫描 serializer 字段边界（确定性）+
  算法物理钳制启发式 → 草案 JSON（`scripts/review_rules_draft.json`），人工确认后增补
  `review/rules.py` 的 `MODULE_PHYSICAL_RANGES`。
- **前端**（`frontend/src/`）：`ResultNode.vue` 审核面板（轮次/结论/触发项/建议/重跑链跟随 +
  PENDING_REVIEW 人工复核弹窗带证据图 + 修正参数 JSON + approve/reject）；
  `api.js` `submitTaskReview`/`fetchReviewEvidence`/`triggerReview`；
  `store.js` `startPolling` 终态判定扩展（success 无 review_data 才停；自动重跑沿
  `rerun_child_id` 跟随链尾）+ `refreshTask`。
- **配置**（`config/settings.py`）：`REVIEW_ENABLED`（默认 true）、`REVIEW_MODEL`（默认空→
  LLM_VISION_MODEL）、`REVIEW_VLM_ENABLED`（默认 true）、`REVIEW_TASK_HOOK`（默认 true）、
  `REVIEW_MAX_ROUNDS`（默认 3）、`REVIEW_AUTO_ROUNDS`（默认 2）、`REVIEW_CONVERGENCE_WINDOW`（默认 2）、
  `REVIEW_VLM_MAX_SIDE`（默认 1024，P9）、`REVIEW_STATS_MAX_SIDE`（默认 512）。
- **随构建优化（§11）**：P1 planner 感知证据注入参照候选（`_collect_evidence` 返回 4 元组）、
  P2 `list_historical_tasks` 质量过滤（只统计 REVIEWED/SUCCESS 且审核通过，FAILED/REJECTED 剔除、
  可选省份细分）、P4 加权收敛、P5 region bbox 子图重跑、P6 建议校验复用模块 JSON Schema
  （`_module_schema`/`_schema_ok`/`_serializer_default`）、P8 审核结论落库回灌历史、UX3 编排层
  `degradations` 聚合随 parse/done 下发（`_run_parallel_delegation` 返回含 degradations）。

## LLM 扩展：报告 Agent（AI 报告生成 + 交互式问答，plan §13，阶段八）

**Report Agent（`apps/agent/agents/report/`，第 6 个 agent，A6 交付定位）**：把任务执行结果（统计/
渲染/审核结论）整理成用户可读的**四段式报告**（`result_data["report"]`）。**确定性编排 + 单次 LLM**
（仿 review agent，不用 run_tool_loop）：素材装载 → 历史同模块对比 → 单次 `chat_completion` → 落库。
report 只编排素材 + 生成文本，**不判定、不重跑、不新建任务、不改任务状态**；VLM 仅对结果渲染图返回
一段描述辅助归因（不直接介入报告判定）。

- **四段式结构**（`result_data["report"]`）：`summary`（一句话结论）/ `spatial_desc`（空间分布与形态）/
  `confidence`（置信度与依据）/ `appendix[]`（附表）/ `sections[]`（可扩展小节）` + `visual_desc`（VLM
  描述或 null）/ `generated_at`；保存走 `add_stage_event("report", agent="report")` 审计，零迁移。
- **工具**（`apps/agent/tools/report_tools.py`，`allowed_agents=("report",)`）：`load_result_summary`
  （复用 `review_tools.load_task_statistics` + result_files 清单 + review_data 摘要 + 可选 VLM 视觉描述，
  `REPORT_VLM_ENABLED` 守卫，失败返回 None 绝不抛）/ `save_report`（落 `result_data["report"]`）/
  `retrieve_history`（查同 module REVIEWED/SUCCESS 终态历史 report 摘要，`_shorten_report` 截断）。
- **task_brief（§13.6）**：`prompts.py` 代码层拼装（零 LLM）——`{user_intent, module, params, region,
  plan_steps, agent_trace, review}`，≤2k，不整段复制 Lead 上下文；`knowledge_cards.py` 11 模块静态知识卡
  注入 system prompt（确定性，替代 RAG，§13.6 关键决策⑥），未知模块回退「默认」。
- **闭环载体 = Celery 信号链**（`apps/agent/tasks/report.py`）：`register_signals()` 仿 review 的
  `_stash_prev_status`（pre_save）+ `_maybe_dispatch_report`（post_save），`_reportable(instance, prev)`
  守卫：终态（REVIEWED，或 SUCCESS 且无 review_data、审核无进行中）才触发 `dispatch_report.delay`
  （`REPORT_ENABLED`/`REPORT_TASK_HOOK` 守卫）；Celery 不可用 → 同步降级；任何异常降级返回保留现有数据。
- **手动端点**：`POST /api/v1/llm/report`（body `{task_id}`，同步跑 `run_task_report_impl` 幂等重生成，
  响应经 `task.to_dict` 含 `result_data.report`）；`ReportTriggerSerializer`。
- **report_qa 交互问答（§13.7，Lead 内）**：`lead/agent.py` `_run_persistent` 新增 `report_qa` 意图分支
  （`classify.py VALID_INTENTS` 已含）——由会话 assistant 消息 `data["lead_direct"]` 定位最近终态任务 →
  打包 `result_data.report` + 统计 + review_data 注入单次 LLM 回答（`REPORT_QA_MAX_TOKENS` 预算）；文本/
  视觉分流（`_VISUAL_KEYWORDS` 启发式 + 渲染图 `_result_visual_desc` → vision_chat 描述注入归因），
  判失败默认文本路径；复用 `Conversation(agent="lead")`，无新端点。
- **配置**（`config/settings.py`，REVIEW 块之后）：`REPORT_ENABLED`（true）/ `REPORT_MODEL`（回退
  LLM_MODEL）/ `REPORT_TASK_HOOK`（true）/ `REPORT_VLM_ENABLED`（true）/ `REPORT_MAX_TOKENS`（2048，
  生成）/ `REPORT_QA_MAX_TOKENS`（2048，问答）。
- **前端**（`frontend/src/`）：`ResultNode.vue`「AI 报告」面板（四段式 + 小节/附表 + 重新生成按钮调用
  `generateReport` + 追问输入框设置 `store.pendingQuestion`）；`AiChatNode.vue` `send(payload)` 支持
  跨节点追问 + `watch(store.pendingQuestion)` 自动发送 report_qa；`api.js` `generateReport(taskId)` →
  `POST /api/v1/llm/report`；`StageTimeline.vue` report 阶段存在即标记完成。
- **边界红线（用户确认）**：report 生成/问答任一环节失败 → 保留已有数据 + notice，绝不阻断任务主链路、
  不熔断吞掉 `LlmCancelled`（`except LlmCancelled: raise`）；report 为纯文本+图片附件，不改任务
  status/review_data。

## 任务生命周期

1. POST `/api/v1/<module>/process` → 文件保存到 `media/uploads/<task_id>/` → 创建 `TaskResult(status=pending)` → 入队 Celery 任务
2. Celery 任务以 `(input_paths, bbox, output_dir, output_name, **extra_params)` 调用 `apps.<module>.algorithms.algorithm.run()`
3. `run()` 返回 `{"filename": "/path/to/result"}` 字典 → 保存到 `TaskResult.result_files`
4. 完成后：结果文件可通过 `/tasks/<id>/download?file=<name>` 获取，任务状态响应中包含渲染数据（TIF 对应 base64 PNG，.geojson 对应 GeoJSON）

## 设置

- 在 `manage.py` 中通过 `python-dotenv` 加载 `.env`
- 通过 `config/settings_local.py` 覆盖（不提交，在 `settings.py` 末尾导入）。用于 Windows 本地 GDAL 路径和 `CELERY_TASK_ALWAYS_EAGER`
- 测试：使用 `--settings config.test_settings`，该配置设置 `CELERY_TASK_ALWAYS_EAGER = True`（无需 Redis），且两个数据库均使用 MySQL

## 测试

```powershell
# 运行全部测试（通过 manage.py 默认或显式使用 test_settings）
python manage.py test apps --settings config.test_settings

# 运行指定 app/类/测试方法
python manage.py test apps.foundation.tests.test_api --settings config.test_settings
python manage.py test apps.foundation.tests.test_api.HealthCheckTests --settings config.test_settings
python manage.py test apps.foundation.tests.test_api.ProcessEndpointTests.test_process_with_valid_file --settings config.test_settings
```

- 测试使用 `django.test.TestCase`（不使用 pytest）。不存在 pytest 配置文件
- `test_async.py` 需要 Redis（不可用时优雅跳过）。其他测试均可在无需 Redis 的情况下使用 eager Celery 运行
- `test_settings.py` 将两个数据库都覆盖为 MySQL（单元测试不需要 PostGIS）

## 开发工作流

```powershell
# 首次安装
pip install -r requirements.txt
copy .env.example .env
python manage.py migrate --settings config.settings
python manage.py migrate --database=spatial --settings config.settings

# 运行开发服务器
python manage.py runserver --settings config.settings

# 本地开发配置（settings_local.py）存在时自动生效
```

## Git 工作流

- **⚠️ 每次开发必须先创建新分支，严禁直接在 `main` 分支上开发或提交**：`git checkout -b <type>/<简短描述>`（type 与 Conventional Commits 一致：feat/fix/docs/refactor/chore 等），任务完成后合并回 `main` 并删除分支
- **小步提交**：每完成一项开发、修复或文档编写，立即提交一次
- **提交信息使用 Conventional Commits 格式，说明部分用中文**：`<type>(<scope>): <中文描述>`，如 `feat(leg_ena): 新增 bbox 校验`、`fix(water_auto): 修复 waterbody.tif 缺失问题`
- 常用 type：`feat`（新功能）、`fix`（修复）、`refactor`（重构）、`docs`（文档）、`chore`（构建/杂务）、`perf`（性能）、`test`（测试）
- **测试代码不入库**：`**/tests/`、`config/test_settings.py` 及测试数据已在 `.gitignore` 中排除
- **禁止提交** `.env`、`config/settings_local.py` 等敏感/本地配置（已在 `.gitignore` 中排除）

## Docker

```bash
docker compose up -d --build
# 健康检查：curl http://localhost/api/v1/leg_occupy_land/health/
# 容器内：docker compose exec django python manage.py <command>
```

7 个服务：django（gunicorn+uvicorn :8000）、celery_worker、celery_beat、redis、mysql、postgis、nginx（:80）。

## 关键约定

- 每个模块 app 必须提供 `algorithms/algorithm.py`，其中包含符合上述签名的 `run()` 函数 — 或者定义自己的 `tasks.py`，其中任务函数直接调用它
- `apps/foundation/tasks/execute.py:execute_algorithm` 是通用兜底实现；大多数 app 在 `apps/services/<module>/tasks.py` 中定义自己的任务
- `apps/api/v1/common/serializers.py` 中的 `sanitize_filename()` 会清除上传文件名中的路径遍历、空字节和危险字符
- 临时文件 TTL：`TEMP_TTL_MINUTES`（默认 1440 分钟 = 24 小时）
- Dockerfile 中引用的 `scripts/entrypoint.sh` 仓库中尚不存在
- 无 CI 配置、无 pre-commit、无 Makefile、无 pyproject.toml
- 每当上下文窗口超过40%后自动触发/compact，需选择合适的时机，不需要人工同意
