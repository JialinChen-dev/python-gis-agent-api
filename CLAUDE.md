# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## 项目概览

Django + DRF 单体内应用，用于遥感影像处理算法服务（由 FastAPI 迁移到单端口架构）。依赖见 `requirements.txt`（Django 4.2 / DRF 3.15，GDAL、rasterio、geopandas、PyTorch）。文档配套：`AGENTS.md`、`docs/接口测试请求指南.md`（各模块完整参数/参照依赖 + 阶段零小节）、`deploy.md`、`docs/策划方案1.0.md`（Agentic 工作流总方案，6 阶段路线）。

- `config/` — Django 项目配置、URL 路由、数据库路由（`db_router.py`）
- `apps/core/` — 公共库：`BaseViewSet`、`BaseProcessSerializer`、`TaskResult` 模型、Celery 配置、`FileStorage`、异常处理器、分页、多光谱波段映射、TIF 元数据（`tiff_meta.py`）
- `apps/agent/` — 智能体逻辑层（多智能体架构，app 注册名 `llm`）：`agents/`（子智能体注册表：`llm_param` **Lead 主编排** LLM 参数解析 + `vlm_vector` VLM 矢量精修 + `planner` 参数规划 + `review` 审核闭环 + `report` AI 报告生成 + `lead` 主 agent）、`tools/`（工具注册表，param 6 + vector 5 + plan 6 + review 4 + report 4 + orchestrator 2：含 `orchestrator_tools.py` 委派/挂起工具）、`util/`（llm_client/vision/context/cancel/summarize/precheck/confirm/execstate 通用层）；对话记忆（Conversation/Message，`agent` 字段隔离 + `status` 编排状态机）+ Lead 双循环编排（计划循环 + SSE 执行循环，阶段四起并行委派 + execstate 跨会话游标）+ 阶段零 precheck。详见 AGENTS.md「LLM 扩展：多智能体架构」「LLM 扩展：Lead 双循环编排」
- `apps/llm/` — **遗留死代码目录（勿改）**，`service.py` 未注册；实际逻辑在 `apps/agent/`（app label=`llm`）
- `apps/imagery/` — 影像目录（PostGIS）：`ImageRecord` 模型 + `search_catalog()` 检索 + `dispatch_to_workflow()` 派发算法，替代影像推荐与工作流调用共用
- `apps/<module>/` — 11 个算法模块，每个固定结构：`views.py`、`urls.py`、`serializers.py`、`tasks.py`、`algorithms/algorithm.py`

11 个算法模块 + `imagery` 均注册在 `SPATIAL_APPS`（走 spatial 库；imagery 非算法模块，仅数据库路由用）：`atmos_trace`、`black_water`、`clip_connectfunc`、`est_ph`、`forest_land_optics`、`leg_ena`、`leg_occupy_land`、`leg_tsm`、`sea_ea`、`vgt_des`、`water_auto`、`imagery`。

## 常用命令

```powershell
# 初始化
pip install -r requirements.txt
copy .env.example .env
python manage.py migrate --settings config.settings
python manage.py migrate --database=spatial --settings config.settings

# 运行开发服务器
python manage.py runserver --settings config.settings

# 运行全部测试（无 pytest，使用 django.test.TestCase）
python manage.py test apps --settings config.test_settings

# 运行指定 app / 类 / 测试方法
python manage.py test apps.core.tests.test_api --settings config.test_settings
python manage.py test apps.core.tests.test_api.HealthCheckTests --settings config.test_settings
python manage.py test apps.core.tests.test_api.ProcessEndpointTests.test_process_with_valid_file --settings config.test_settings
python manage.py test apps.llm.tests.test_precheck apps.core.tests.test_tiff_meta --settings config.test_settings  # 阶段零
python manage.py test apps.imagery --settings config.test_settings  # 影像目录（PostGIS 空间查询）

# Docker 部署
docker compose up -d --build
docker compose exec django python manage.py <command>
```

要点：

- 测试必须带 `--settings config.test_settings`：该配置 `CELERY_TASK_ALWAYS_EAGER=True`（无需 Redis）。`default` 库指向本地 MySQL；`spatial` 别名指向**本地 PostGIS**（`apps.imagery` 影像目录空间查询可真实验证），测试专用路由 `_TestRouter` 只把 `imagery` 路由到 spatial，其余走 default（勿改用完整 `db_router.SpatialRouter`——`atmos_trace_result` 存在跨库外键到 `core.TaskResult`，全量路由会导致迁移到 spatial 报错）。GDAL/PROJ 环境已在 test_settings 兜底（含 rasterio 自带 proj_data）。
- 若上次测试异常残留 `test_spatial_db`，Django 会交互询问删除，CI/脚本中加 `--noinput`。`apps/core/tests/test_async.py` 需要 Redis 且要求**无本地 celery worker 消费消息**（有 worker 在跑会断言失败）。
- Windows 本地开发：GDAL/PROJ 路径与 `CELERY_TASK_ALWAYS_EAGER` 在 `config/settings_local.py` 中配置（不提交，`settings.py` 末尾自动导入）。settings_local 里 water_auto 参照文件路径指向 `srcdata/`。
- 无 CI、无 pre-commit、无 Makefile、无 pyproject.toml。

## Git 工作流

- **每次任务开始先创建新分支**：`git checkout -b <type>/<简短描述>`（type 与 Conventional Commits 一致：feat/fix/docs/refactor/chore 等），任务完成后合并回 `main` 并删除分支
- **小步提交**：每完成一项开发、修复或文档编写，立即提交一次
- **提交信息使用 Conventional Commits 格式**：`<type>(<scope>): <description>`，如 `feat(leg_ena): add bbox validation`、`fix(water_auto): handle missing waterbody.tif`
- 常用 type：`feat`（新功能）、`fix`（修复）、`refactor`（重构）、`docs`（文档）、`chore`（构建/杂务）、`perf`（性能）、`test`（测试）
- **测试代码不入库**：`**/tests/`、`config/test_settings.py` 及测试数据已在 `.gitignore` 中排除
- **禁止提交** `.env`、`config/settings_local.py` 等敏感/本地配置（已在 `.gitignore` 中排除）

## 数据库：MySQL + PostGIS 双库

| 别名 | 引擎 | 用途 |
|---|---|---|
| `default` | MySQL | 业务数据（core.TaskResult、auth、admin） |
| `spatial` | PostGIS | 11 个算法模块的模型数据 + `imagery` 影像目录（`image_record`） |
| `forest_land_optics` | PostGIS（远程） | settings.py 中定义的第三个别名，当前 app 代码未直接引用 |

`config/db_router.SpatialRouter` 按 app_label 路由：`SPATIAL_APPS` 中的模块读写 `spatial` 库，其余（含 `apps.core`，所以 `TaskResult` 存 MySQL）写 `default` 库。

## 架构与请求流程

`config/urls.py` 自动导入所有 `apps.*.urls` 并挂载到 `api/v1/<module>/`。无认证、无 Browsable API、仅返回 JSON。每个模块用 `DefaultRouter(trailing_slash=False)` — 注意**无尾部斜杠**：

```
/api/v1/<module>/
  GET  health         → {"status":"ok","service":"<module>"}
  POST process        → 上传文件、创建 TaskResult、入队 Celery
  GET  tasks/<id>     → 状态 + result_files/render_data
  GET  tasks/<id>/download?file=... → 下载结果文件
  POST cleanup        → 删除过期 TaskResult（TTL=TEMP_TTL_MINUTES）
```

`apps/llm` 额外端点：
```
/api/v1/llm/
  POST parse              → 阶段一：大模型参数解析 + Lead 计划循环（Function Calling；可选 multipart `tif_file` 或 `tif_ref`（preview 落盘 TIF 路径，恢复条目免二次上传）触发 VLM bbox 精修；**带 TIF 的检测需求恒先弹计划卡**：响应 `mode="plan"`+`awaiting_approval`（steps 为空给通用编排兜底计划），确认带 `approved_plan` 重发跳过计划段；匹配固定流水线则返回 `mode="plan_workflow"`（无 run_id），确认带 `approved_workflow` 重发启动。**方案一（计划卡返回 llm_param 参数）**：`mode="plan"` 与 `mode="plan_workflow"` 的计划响应都先在 `_parse`/`_try_workflow` 前调一次 `extract_single_shot`（`LeadAgent._plan_param_extract`，失败降级空参数不阻断）并带 `module/params/confidence/region`，前端计划卡展示「参数提取（第一步）」、执行卡概览回退读该参数（`execParamSource`），执行阶段各自重提取。详见 AGENTS.md「LLM 扩展：Lead 双循环编排」「LLM 扩展：WorkflowTool 工作流工具」）
  POST stream             → 阶段三/四：SSE 执行循环（body `conversation_id`+`plan`+可选 `tif_file`/`tif_ref`，事件流 plan/agent_started/agent_finished/agent_confirm_request/agent_trace/**lead_exec**（Lead 直属执行兜底产出算法任务，含 task_id/module）/done；同会话并发双流 → 409；断连重连跳过已完成步骤、复用挂起确认续等）。**前端执行循环卡片**（AiChatNode）：`execStepStates` 每步细节从 `agent_trace` 按 index 原位回填，执行概览恒展示 agent 参数提取结果（模块+参数，不依赖 llm_param 是否独立步骤）；执行进度不再刷聊天 system 消息，统一由动态执行卡片承载。`runtime.run_workflow` 的 `agent_trace` 经 `_trace_result_payload` 附 `module/params/plan_params`（工作流执行阶段 llm_param/planner 结果也随 trace 下发）；**步骤状态**：显式 `degraded` 才标红，良性 `skipped`（条件不满足/无参照矢量/无可确认内容）为中性「已跳过」。**Lead 直属执行兜底**：委派完成后若 module+TIF 已知，合并 planner `plan_params` + vlm_vector `refined_polygons`（→`params.refine_vector`）+ `_infer_default_province` 回填单省（永定河→北京市），`create_task_and_enqueue` 建算法任务（**默认走模块自有任务 `<module>_task`**，非通用 execute_algorithm——后者硬编码 `input_paths` 对 clip_connectfunc 等非通用签名会 TypeError）。**WorkflowTool 模式**：body 可选 `workflow_run_id`（start_workflow 返回的 run_id）→ 走代码层流水线执行（事件流首事件 `workflow_started` 带 run_id/steps，`agent_finished` 带 `cache_hit`，done 带 `workflow_summary`），详见 AGENTS.md「LLM 扩展：WorkflowTool 工作流工具」
  POST confirm            → 确认点上行（body `confirm_id`+`approved`+可选 `feedback`，恢复挂起的子 agent）
  POST cancel             → 停止当前对话（body `conversation_id`+可选 `scope` round|loop）：写入 Redis 取消令牌（`apps/agent/util/cancel.py`），执行中的 parse/精修链路轮询命中即抛 `LlmCancelled` → 返回 200 `{"cancelled":true}`（前端「停止」按钮：`AbortController` + cancel 端点，详见 AGENTS.md「LLM 扩展：对话停止」）
  POST precheck           → 阶段零：上传 TIF 质量预检 + 大气校正选型（同步两段式降级确认，见下）
  POST review             → 手动重审（body `{task_id}`，同步跑一次审核，auto_rerun=False）
  POST report             → 手动生成/重新生成报告（body `{task_id}`，同步跑一次 report agent，幂等覆盖 `result_data.report`，详见 AGENTS.md「LLM 扩展：报告 Agent」）
  GET/POST/DELETE conversations → 对话记忆（短期滑动窗口 + 长期 MySQL 会话）
```

**VLM 参照矢量面精修（阶段一 A3，自包含 skill）**：`apps/agent/agents/vlm_vector/agent.py` 的 `refine_vector(module, tif, ref_gdf_4326, intent)` 是自包含精修 skill——以 `VECTOR_REFINE_MODEL`（默认 `qwen3-vl-plus`，独立于预检 flash；**qwen-vl-max 会把工具当文本返回，禁用**）为底层、Function Calling 工具循环（对照「矢量编辑工具契约」：`add_vector(bbox, attributes)` / `delete_vector(id)` / `modify_vector(id, geometry, attributes)` + `get_extent`/`view_region`/`finalize_polygon`，JSON 数组形式）驱动，**强制工具**：`tool_choice=required` 每轮必调、末轮指定 finalize 兜底收敛、`VECTOR_REFINE_MAX_TOKENS=4096`、循环到 finalize 或 `VECTOR_REFINE_MAX_STEPS=10`，provider 拒收时降级 auto 重试。**finalize 未显式调用的收敛**：部分 provider 不落 `tool_choice={"function":{"name":"finalize_polygon"}}`（静默忽略）→ 末轮强制 finalize 落空、循环耗尽但 `finalized=False`；此时 add/delete/modify 已实时作用于面集，**自动提交当前面集为最终结果（degraded=False）**并记自动提交 action，交由确认门让用户批准/反馈重精修，不再降级「未提交 finalize」且跳过确认；仅 VLM 异常与空产出才降级。VLM 看**完整分辨率渲染图**（`apps/core/raster.py:render_overlay_polygon`，参照面叠加）判断参照面**漏加/多余**并增删改（「无需修改返回空数组 []」= 调 `finalize_polygon` 收敛；geometry 以 bbox 形式传入，attributes 落到 GeoJSON properties）。**面集本机维护**：几何由 `apps/core/featuremask.py:measure_feature_region` 像素检测生成，VLM 只回传工具调用、绝不回显坐标（避免撑爆 token）。**bbox 裁剪不做 VLM 像素精修**，仅本地判断（响应 `bbox_check`）。**CV 精确计算闭环（精度提升）**：`add_vector`/`modify_vector` 已改用 `measure_feature_regions`（多连通域，确定性跳过 grabCut）产出的精确多边形入库（贴合影像边缘、非外接框矩形）；新增 `scan_features(bbox, max_polys)` 场景级批量提案，从零勾画优先用其提候选再 `delete/modify` 甄别；回灌模型仍只含轻量标量摘要（面积/周长/质心/占比/置信度），坐标只进服务端面集。**后续优化（未实现）**：参数化 `compute_index(bbox, index, threshold)` 扩到无固定光谱指数模块（atmos_trace/leg_occupy_land 等 `feature_index` 返回 None 的模块）；受限 op-code 沙箱（延迟 +5~15s/动作、内存 +80~150MB/实例），暂以声明式为准。**空参照面从零勾画（永定河场景）**：参照面集为空不再提前降级，VLM 基于影像用 `add_vector` 从零勾画目标区域（如"永定河"水系）、`finalize_polygon` 提交；勾画成功返回面集（非降级），未产出任何区域才降级"从零勾画失败"。勾画/精修面经委派 trace 的 `refined_polygons` 传到 `/stream` 执行层，作为 `params.refine_vector` 覆写算法参照面。挂进 parse（带 tif_file 时触发），响应含 `vector_refinement`（orig/refined GeoJSON FeatureCollection + confidence/steps/actions/degraded/reason）**+ `orig_render`/`refined_render`（1024px 影像+红面叠加 base64 data URL）**供前端人工确认；缓存只存 polygon、预览现渲染（`VECTOR_REFINE_PREVIEW_SIDE=1024`），`conversation_message.data` 持久化经 `_persist_sanitized` 剥离预览。参照面查询：`apps/core/ref_vector.py:query_ref_vector`（PostGIS `s_features`+`common_user_vectors` 按 model_type+province/name+ST_Intersects）；模块→model_type 见 `REF_MODEL_TYPES`。**补充指令重精修端点**：`POST /api/v1/llm/bbox_refine`（`tif_file`/`module`/`province`/`area_name`/`bbox`/可选`ref_polygons`/`instruction`）重跑 VLM。前端已接入：`parseParams` 为 multipart（`tif_file` 挂本地已选 TIF，`history/files` JSON 字符串由 `apps/api/v1/agent/serializers.py:JsonListField` 还原），AI 对话解析（`AiChatNode.vue`）自动触发精修。**前端"算法区域精修"节点**（`frontend/src/workflow/nodes/RefineNode.vue`，流水线第 4 节点）内置 VLM 参照面精修开关（**默认开启**，`localStorage('bbox_refine_enabled')` 持久化）；开关关闭 → `send()` 不传 `tif_file` 直接执行；开关开启 → 节点内展示 原面→精修面 面数+置信度 + **两张红面叠加预览图并排对比**，`store.submit()` 执行前**只要本轮有 `vector_refinement` 一律弹窗**（`RefineConfirmDialog.vue`，Promise 桥接），弹窗同样并排渲染原面/精修面预览图，三按钮（确认用精修面 / 放弃回退原面 / 取消执行）+ **补充指令输入框重精修**；无变化/降级/跳过也展示并询问，**绝不静默降为原面**；本次会话未做对话解析则提示先对话不执行（`frontend/src/store.js` 门控）。**自动启动**：开关开启 + 已传 TIF + 模块已锁 + 参数含 province/area_name 且本轮无精修结果时，RefineNode `watch` → `store.maybeAutoRefine()` 自动调 `/api/v1/llm/bbox_refine`（800ms 防抖 + `refiningRefine` 去重，失败静默），结果写回 `store.vectorRefinement`，无需先做对话解析。**任务级覆写**：确认用精修面 → `params.refine_vector`（GeoJSON）透传 → 7 个参照模块（leg_ena/forest_land_optics/leg_occupy_land/leg_tsm/clip_connectfunc/vgt_des/water_auto）algorithm.run() 在 create_shp（water_auto 栅格化掩膜）后用 `refine_vector_to_gdf` 覆写，不动 PG 表。`POST /api/v1/{module}/preview`（`BaseViewSet.upload_preview`）返回影像 bounds 供前端叠加渲染。**红线#3 修订（用户确认）**：本路径允许完整分辨率渲染图上传公网 VLM API（原始 TIF 二进制仍不直接外发，渲染后发）；`PRECHECK_MAX_IMAGE_SIDE=512` 预检路径不受影响。配置见 `settings.VECTOR_REFINE_*`（旧 bbox 像素精修死代码 `refine_bbox`/`BBOX_REFINE_*` 已移除，不再触发）。

**阶段零 precheck（两段式降级确认，业务红线）**：任何降级（VLM 失败 / 大气校正占位 / 影像目录无匹配）**必须经用户同意**，绝不静默兜底。第一段上传 TIF 返回 `need_decision` 待确认列表 + `provisional` 预览；第二段带 `decisions=[{decision_id, consent}]` 重跑，`consent:false` → `verdict="aborted"` 中断。降级点 `decision_id`：`vlm_failed` / `atmos_not_configured`（占位恒触发）/ `recommend_unavailable`。

**WorkflowTool 工作流工具（`docs/WorkflowTool工作流工具方案.md`，已实施）**：tool-based workflow（Anthropic Agent SDK background tasks 同构）——一次 tool_use 进入主循环，编排代码层确定性执行，中间结果存 `apps/agent/workflow/`（states/nodes/compiler/journal/runtime/resume 6 文件 + `__init__` 注册表）的**磁盘 journal**（`MEDIA_ROOT/workflow_journals/<run_id>/`：state.json + events.jsonl + results/，不进对话历史），支持 `resume_from_run_id` 按**步骤哈希缓存**（sha256({node, inputs, prompt_version})）复用未改步骤。三个 Lead 直属工具（`tools/workflow_tools.py`，executor 注入 `agents/lead/orchestrate.py`）：`start_workflow(workflow_id, inputs)`（白名单 + input_schema 双重校验 → journal 登记 `{run_id, status:"queued"}`）/ `query_workflow(run_id)` / `resume_workflow(run_id, inputs_override?)`。**预注册单条通用多态流水线 `algorithm_pipeline`**（8 节点：parse → confirm_params★ → refine → confirm_refine★ → plan → execute → review → report，11 模块通用、模块由 param 锁定/planner 路由；旧 `leg_occupy_land_pipeline` 已删，`_DEPRECATED_WORKFLOW_MAP` 映射旧 run_id 解析）。**流水线确认点与闭环**：`confirm_params`/`confirm_refine` 两处经 confirm_factory 弹窗（`confirm_refine` content 带 `kind:"refine_confirm"` + orig/refined_render 预览图 + 面数/置信度，前端并排渲染；拒绝带补充指令 → 有界重跑 refine `retry_max`=2，workflow 内 vlm_vector 传 `confirm_handler=None` 免双弹窗）；execute 节点写 `result_data["_workflow_run_id"]` 抑制审核/报告信号双跑；review 节点轮询算法任务终态（2s 指数退避至 10s、600s 超时 degraded）幂等调 `run_task_review_impl`（planner/review/report 三者在工作流内调用正常，均无 finalize 式伪故障，已核查）；report 节点门控调 `run_task_report_impl`。**report 伪判定修复**：`report` agent 熔断降级返回 `{"degraded":True,"existing_report"}` dict 时节点须识别之（`bool(report)` 不误判「报告已生成」）；审核 `not_meet` 发起自动重跑（父 `review_data.rerun_child_id`）时报告由重跑子任务信号链闭环，属良性交接不标红（skipped 非 degraded），仅真实未通过才 degraded 标红。**R1 计划先行确认门**：Lead 对话入口（`agents/lead/agent.py` `_try_workflow`）在 lead_decide 前置 workflow 分支：模型匹配流水线 → **不启动、产出计划提案**（`save_pending_plan` `util/planstate.py` 登记待确认计划，Redis `llm:plan_pending:*` TTL=`AGENT_PLAN_TTL`；返回 `mode="plan_workflow"` + plan/steps + `awaiting_approval`，**无 run_id**，steps 用节点 `label` 中文文案）→ 前端确认带 `approved_workflow={workflow_id, inputs}` 重发 → `_start_approved_workflow`（`start_workflow_executor` 真正启动落 run_id + `clear_pending_plan`）→ 前端自动调 `/stream?workflow_run_id`；`approved_workflow.workflow_id` 为空 → 确认「按通用编排执行」走通用 parse；有待确认计划且非确认 → `_revise_workflow_plan`（Lead 修订计划，不启动，无法匹配流水线则 plan 明示按通用编排）。**前端**（`frontend/src/`）：`api.js parseParams` 支持 `approvedWorkflow`；`store.js` `pendingWorkflow` 状态 + `applyWorkflowPlan`/`approveWorkflow`（确认带 approved_workflow 重发 → 启动后自动接续）；`AiChatNode.vue` AI 工作流计划卡片（确认/修改走对话）；`LeadConfirmDialog.vue` 精修确认分支（kind ∈ `vector_refine_confirm`/`refine_confirm` 并排渲染原面/精修面预览图 + 反馈输入框）。SSE 复用 outbox/confirm/execstate，事件首 `workflow_started` 带 run_id/steps、`agent_finished` 带 `cache_hit`、done 带 `workflow_summary`；断连重连 journal steps 全缓存命中）。配置 `WORKFLOW_ENABLED`/`WORKFLOW_JOURNAL_ROOT`/`WORKFLOW_JOURNAL_TTL`(604800)/`WORKFLOW_CACHE_ENABLED`/`WORKFLOW_MAX_STEPS`(2)/`AGENT_PLAN_TTL`(300)/`WORKFLOW_TASK_WAIT_TIMEOUT`(600)/`WORKFLOW_TASK_POLL_INTERVAL_MIN`(2)/`_MAX`(10)，journal 清理挂靠 cleanup 端点。详见 AGENTS.md「LLM 扩展：WorkflowTool 工作流工具」。

任务生命周期：

1. `POST process`：文件存 `media/uploads/<task_id>/` → 创建 `TaskResult(status=pending)` → 入队 Celery 任务（多数模块调用自己 `tasks.py` 里的任务，或通用 `apps/core/tasks.py:execute_algorithm`）。
2. `create_task_and_enqueue`（公共任务工厂，`apps/foundation/tasks/task_factory.py`）**默认入队优先模块自有任务 `<module>_task`**（与各模块 views.process 一致，正确处理各自 `run()` 签名；clip_connectfunc 为 `run(tif_path, province, work_dir, bbox, refine_vector)` 非通用签名，通用 `execute_algorithm` 硬编码 `input_paths` 会 TypeError），找不到才回退通用 `execute_algorithm.delay`。
3. `run()` 返回 `{"filename": "/path/to/result"}` 字典 → 存入 `TaskResult.result_files`。
4. 成功后：`tasks/<id>` 响应带 `render_data`（TIF→base64 PNG、.geojson/.shp→GeoJSON），结果文件经 `download?file=<name>` 下载。

## API 约定

- 无认证（`AllowAny`，`UNAUTHENTICATED_USER=None`），仅 JSON。
- 错误格式：`{"error": "<detail>", "status_code": N}`（`apps/core/exceptions.py` 统一处理）。
- 分页：`?page=1&page_size=20`（最大 100）。
- 上传：multipart/form-data，字段名 `input_files`（同名多文件，无需方括号）；可选参数 `bbox`（minlon,minlat,maxlon,maxlat，缺省=全幅）、`output_name`（默认 result）。
- 允许的扩展名与大小上限由各模块 serializer 的 `allowed_extensions` / `max_upload_size_mb` 定义。

## 模块约定

- 各模块 serializer 继承 `apps/core/serializers.py` 的 `BaseProcessSerializer`（含 `input_files`/`bbox`/`output_name` 字段与校验）。`sanitize_filename()` 会清除上传文件名中的路径遍历、空字节和危险字符。
- `apps/core/tasks.py:execute_algorithm` 是通用兜底实现：用 `inspect.signature(mod.run)` 过滤参数后调用 `run()`。多数 app 在 `apps/<module>/tasks.py` 中定义自己的任务。
- `apps/core/spectral.py:get_spectral_bands()` 按波段数识别 Sentinel-2 / Landsat 8/9 / GF 传感器的波段号映射（blue/green/red/nir/swir），多光谱算法共用。
- **外部参照依赖**（关键约束，缺失即任务 FAILED）：
  - 6 个模块（clip_connectfunc / forest_land_optics / leg_ena / leg_occupy_land / leg_tsm / vgt_des）依赖 PostGIS `s_features` / `common_user_vectors` 表（按 `model_type` + province/area_name **逐字符精确匹配**，如 `江西省` ≠ `江西`）。导入命令：`python manage.py insert_pg_data <wkt|geojson|list> --province ... --name ... --model-type ...`（位于 `apps/leg_ena/management/commands/insert_pg_data.py`）。
  - `water_auto` 依赖 `srcdata/` 文件型参照（`waterbody.tif` 水体掩膜、`HAB_visual.shp` 水华真值），路径经环境变量 `WATER_AUTO_WATERBODY_PATH` / `WATER_AUTO_HAB_SHP_PATH` 配置。
  - `sea_ea` 依赖 U-Net 权重 `apps/sea_ea/algorithms/logs/last_epoch_weights.pth`（当前缺失）。
  - 各模块完整的上传文件数、必传参数、参照明细见 `docs/接口测试请求指南.md`。
- **影像目录（`apps/imagery`，PostGIS `image_record` 表）**：替代影像推荐（precheck 的 `recommend_alternative` → `search_catalog`）与 LLM 工具（`apps/agent/tools/param_tools.py` 的 `SearchCatalogTool` / `DispatchImageTool`）共用。`search_catalog` 按 bbox 相交（footprint ST_Intersects）+ 日期 + 云量过滤返回记录（不含 file_path）；`dispatch_to_workflow(image_id, module, params)` 用库中 file_path 直接创建 TaskResult 并入队 `execute_algorithm`（复用 `apps/core/tasks.py`），参数校验复用 `apps/agent/agents/llm_param/validate.py:validate_params`。影像导入方式待定（用户后续自行补充）。
- `srcdata/` 存放算法外部参照文件，Docker 挂载为 `/mnt/srcdata`，Windows 本地在 `settings_local.py` 中覆盖为绝对路径。
- 临时文件 TTL：`TEMP_TTL_MINUTES`（默认 1440 分钟 = 24 小时）。

## 设置与部署

- `manage.py` 通过 `python-dotenv` 加载 `.env`；`config/settings_local.py` 覆盖（不提交，Windows 本地含 GDAL/PROJ 路径兜底）。
- **LLM/VLM/Embedding 请求直连不走系统代理**：`apps/agent/util/llm_client.py:_chat` 与 `apps/agent/agents/llm_param/rag.py:embed_texts` 的 requests 调用显式传 `proxies={"http": None, "https": None}`（系统代理如本地抓包/加速软件会返回自身证书导致 `unable to get local issuer certificate` SSL 验证失败）。
- **RAG 知识库 embedding 并行（`lead/rag.py`）**：`embed_texts` 的 batch 外呼由串行改为小并发（`_EMBED_WORKERS=4`，`RAG_EMBED_WORKERS=1` 回退串行）。根因：docs 切块 ~303 块 → 31 批串行 embedding，冷构建实测 ~76s，卡住普通对话撞 kb 意图（文本/视觉模型本身 1~3s，非模型慢）；并行后构建 ~10s、检索 ~0.7s，任一 batch 失败仍降级关键词检索。`LLM_DISABLE_THINKING` 默认 `true`（仅 qwen 注入 `enable_thinking=false`），非响应慢原因。
- **公网 LLM 请求超时自动重试**：`_chat` 对 `requests.RequestException`（`Read timed out`/connect）做 `LLM_TIMEOUT_RETRIES`（默认 2，0=关闭）次小退避重试，重试前再查取消令牌。原因：dashscope 等对大上下文 agentic 调用（lead_decide/orchestrate/L1 审核）常见单次 60s 读超时，不重试会假性降级「意图识别不可用 / L1 审核不可用 / 按 parse 处理」。
- **`.env` 装载用 `override=True`**：`manage.py` 与 `apps/foundation/tasks/celery.py` 都调用 `load_dotenv(override=True)`，保证 `.env` 真源覆盖环境里可能残留的空 `LLM_*` 变量；否则某入口曾 `export LLM_BASE_URL=`（空）会让 `settings.LLM_BASE_URL` 为空 → 外部 LLM 持续报「LLM 未配置」（意图识别/L1 审核降级、按 parse 处理）。
- 阶段零视觉 VLM 配置：`LLM_VISION_MODEL`（默认 `qwen3-vl-flash`）、`LLM_VISION_API_KEY` / `LLM_VISION_BASE_URL`（独立于文本 LLM key，未设回退 `LLM_API_KEY`/`LLM_BASE_URL`）；`LLM_VISION_MAX_TOKENS`（默认 2048）、`LLM_VISION_DISABLE_THINKING`（默认 true，仅对 qwen 系列注入 `enable_thinking=false`，避免思考内容抢占预算导致 VLM 未调 finalize_polygon）；预检阈值 `PRECHECK_CLOUD_THRESHOLD`（60）/ `PRECHECK_STRIPE_THRESHOLD`（50）。**替代影像推荐走影像目录数据库（`apps.imagery`，PostGIS），无外部检索 API**。
- Docker：7 个服务 django（gunicorn+uvicorn :8000）、celery_worker、celery_beat、redis、mysql、postgis、nginx（:80）。细节见 `deploy.md`。
