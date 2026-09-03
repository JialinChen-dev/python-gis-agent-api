# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## 项目概览

Django + DRF 单体内应用，用于遥感影像处理算法服务（由 FastAPI 迁移到单端口架构、按 Claude 式分层重构）。依赖见 `requirements.txt`：**Django 4.2.16 / DRF 3.15**，GDAL / rasterio / geopandas / PyTorch / celery，双数据库（MySQL + PostGIS），LLM + VLM 智能体编排层（app 注册名 `llm`）。

> **文档同步约定（强制）**：每次修改代码/配置后，必须把**项目补充写入根目录 `开发文档.md`**（唯一长期维护文档，由原 AGENTS.md/CLAUDE.md/开发文档A/C 合并而来），不在 `CLAUDE.md`/`AGENTS.md` 里补充。本文件只给概览与命令，深层约定以 `开发文档.md` 为准（Lead 双循环编排、参照候选字典、VLM 精修、planner、Review、Report、WorkflowTool）。
>
> **产出文档同步（强制）**：若本次改动属于**功能新增/架构/算法/性能优化/技术选型**类的产出（排除纯 bugfix、纯测试、纯文档微调），除按上一条更新 `开发文档.md` 外，还须在 [docs/项目构建产出总结.md](docs/项目构建产出总结.md) **对应章节追加一段产出记录**（做了什么 + 技术方案 + 可量化收益，格式见该文档附录与 §6）。定位：`开发文档.md` 面向协作技术约定，产出文档面向「简历/实习经验素材库」，两者并行维护，不要省略任一个。

## 分层架构（依赖单向向内：api → agent → services → foundation，禁止反向）

- `config/` — L1 入口：Django 配置、显式 URL 路由、数据库路由（`db_router.py`：`SpatialRouter` 把 `SPATIAL_APPS` 的模型写入 PostGIS）
- `apps/api/` — L2 接口层（纯 HTTP 契约，薄）：`v1/common/`（`BaseViewSet`、`BaseProcessSerializer`、分页、异常、权限）、`v1/modules/<module>/`（11 模块 views/serializers/urls）、`v1/agent/`（llm 对话+SSE 流式）、`urls.py` 显式路由
- `apps/agent/` — L3 逻辑层（app label=`llm`）：`agents/`（子智能体注册表，`__init__.py` AGENTS 唯一事实源 + `AppConfig.ready()` fail-fast 校验：`llm_param` **Lead 主编排** / `vlm_vector` VLM 矢量面精修 / `planner` 参数规划 / `review` 审核闭环 / `report` AI 报告 / `lead` Lead 主 agent）、`tools/`（工具注册表，按 `allowed_agents` 装配，禁反向依赖 agents）、`workflow/`（WorkflowTool tool-based 流水线引擎）、`util/`（llm_client/vision/context/cancel/confirm/execstate/planstate/summarize/precheck）、`models.py`（Conversation/Message，`agent` 字段隔离 + `status` 编排状态机）
- `apps/services/` — L4 服务层：11 个算法模块（每模块固定结构 `views.py`/`urls.py`/`serializers.py`/`tasks.py`/`algorithms/algorithm.py`）+ `catalog/`（影像目录，label=`imagery`）
- `apps/foundation/` — L5 基础设施（label=`core`）：`geo/`（raster/ref_vector/geoutils/spectral/tiff_meta/featuremask/histogram/image_stats）、`storage.py`、`tasks/`（celery / TaskResult / `task_factory.create_task_and_enqueue` 公共任务工厂 / `execute_algorithm`）、`models.py`（TaskResult，含审核状态机 migration 0004）

各 app 的 `label` 保持原名（`core`/`llm`/`imagery`/11 模块名），迁移、表名、db_router 路由均无感。

11 个算法模块：`atmos_trace`、`black_water`、`clip_connectfunc`、`est_ph`、`forest_land_optics`、`leg_ena`、`leg_occupy_land`、`leg_tsm`、`sea_ea`、`vgt_des`、`water_auto`。`apps/core`、`apps/imagery` 旧路径已重构为 `apps/foundation`、`apps/services/catalog`——不要在旧路径下找文件。

## 双数据库

| 别名 | 引擎 | 用途 |
|-------|------|------|
| `default` | MySQL | 业务数据（core.TaskResult、auth、admin、agent 对话） |
| `spatial` | PostGIS | 算法模型数据（11 模块 + imagery 影像目录） |

## 常用命令

```powershell
# 初始化
pip install -r requirements.txt
copy .env.example .env
python manage.py migrate --settings config.settings
python manage.py migrate --database=spatial --settings config.settings

# 运行开发服务器（manage.py 默认已用 config.settings）
python manage.py runserver

# 运行全部测试（无 pytest，django.test.TestCase）
python manage.py test apps --settings config.test_settings

# 运行指定 app / 类 / 测试方法
python manage.py test apps.foundation.tests.test_api --settings config.test_settings
python manage.py test apps.foundation.tests.test_api.HealthCheckTests --settings config.test_settings
python manage.py test apps.foundation.tests.test_api.ProcessEndpointTests.test_process_with_valid_file --settings config.test_settings

# Docker 部署
docker compose up -d --build           # 首次构建并启动（含 entrypoint 自动迁移/collectstatic）
docker compose exec django python manage.py <command>
docker compose logs -f django          # 查看启动日志
```

测试要点：

- **必须带 `--settings config.test_settings`**：`CELERY_TASK_ALWAYS_EAGER=True` 免 Redis，`CELERY_TASK_EAGER_PROPAGATES=True`。`default` 指向本地 MySQL，`spatial` 指向本地 PostGIS（`apps.services.catalog` 影像目录空间查询可真实验证）。测试专用路由 `_TestRouter` **只把 `imagery` 路由到 spatial**，其余走 default——勿改用完整 `SpatialRouter`（`atmos_trace_result` 跨库外键到 `core.TaskResult`，全量路由会导致迁移到 spatial 报错）。GDAL/PROJ 已在 test_settings 兜底（PROJ_DATA 强制指向 rasterio 自带 proj_data）。
- `WORKFLOW_ENABLED=False`、`REVIEW_TASK_HOOK=False` 为测试默认（防真实 VLM/多一次编排调用），相关测试用 `override_settings` 打开 + mock `vision_chat`/`chat_completion`。
- 若上次测试异常残留 `test_spatial_db`，Django 会交互询问删除，CI/脚本加 `--noinput`。`apps/agent/tests/test_async.py` 需要 Redis 且要求**无本地 celery worker 消费消息**。
- Windows 本地：GDAL/PROJ 路径、`CELERY_TASK_ALWAYS_EAGER`、water_auto 参照路径在 `config/settings_local.py` 覆盖（不提交，`settings.py` 末尾自动导入，`load_dotenv(override=True)` 使 `.env` 恒为真源）。

## Git 工作流

- **严禁直接在 `main` 分支开发/提交**：`git checkout -b <type>/<描述>`，完成任务合并回 `main` 并删除分支。
- 提交用 Conventional Commits，说明用中文：`<type>(<scope>): <中文描述>`。
- `**/tests/`、`config/test_settings.py` 及测试数据已在 `.gitignore` 排除；禁提交 `.env`、`settings_local.py`。

## API 约定（详见 AGENTS.md）

- 无认证（AllowAny，`UNAUTHENTICATED_USER=None`），仅返回 JSON，`DefaultRouter(trailing_slash=False)`（**无尾部斜杠**）。
- 错误格式 `{"error": "<detail>", "status_code": N}`；分页 `?page=1&page_size=20`（最大 100）。
- `POST /api/v1/<module>/process` 上传 multipart 字段 `input_files`（同名多文件）。
- 任务生命周期：process → 存 `media/uploads/<task_id>/` → TaskResult(pending) → Celery 入队 → `algorithms/algorithm.py:run()` → 结果存 `result_files` → `/tasks/<id>/download?file=`。完成自动触发 review（信号）→ report（信号），见 开发文档.md「审核-反思-重跑闭环」「报告 Agent」。

## 关键约定

- **前端弹窗**：所有 `el-dialog` 弹窗组件必须添加 `append-to-body` 属性，确保弹窗挂载到 `document.body` 而非被父容器限制。当前已修复：`ResultNode.vue`、`AiChatNode.vue` 中的人工复核弹窗。
- 每个模块必须有 `apps/services/<module>/algorithms/algorithm.py` 的 `run()`（签名 `(input_paths, bbox, output_dir, output_name, **extra_params)`）——大多数模块在自有 `tasks.py` 里调用，`apps/foundation/tasks/task_factory.py:create_task_and_enqueue` 为统一建任务入口（默认优先解析模块自有 `<module>_task`，勿 CDD 硬编码通用 `execute_algorithm` 入参）。
- 任务创建/审核/报告的**公共逻辑全在 foundation**：`task_factory`（建任务+入队，含 attachments 附属文件通道；保存/入队失败任务置 FAILED 并上抛）、Review 信号链（`apps/agent/tasks/review.py`）、Report 信号链（`apps/agent/tasks/report.py`），模块 views 只做薄包装（**禁止覆盖 `process()`**，特殊附件走 `BaseViewSet._process_params_and_attachments` 钩子）。
- **SSRF 防线**：对外 URL（callback_url / Lead http_request）一律过 `apps/foundation/netguard.py:validate_public_url`（仅公网）；water_auto `huang_*_tif` 仅 MEDIA_ROOT 内 .tif/.tiff 且禁 `/vsi*`。
- 临时文件 TTL：`TEMP_TTL_MINUTES`（默认 1440）。上传/预览链路、参照候选字典、LLM 请求配置（qwen 关思考 `enable_thinking=false`、直连不走系统代理、超时重试）、安全加固清单（见「安全加固与代码审查修复」章）等详细实现均见 `开发文档.md`。
- 无 CI、无 pre-commit、无 Makefile、无 pyproject.toml。`apps/llm/service.py` 为未注册遗留死代码，勿修改。