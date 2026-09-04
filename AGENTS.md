# AGENTS.md

Django + DRF 遥感影像处理算法服务。详细设计约定见 `开发文档.md`（唯一长期维护文档）。

## 架构（单向依赖：api → agent → services → foundation，禁止反向）

- `config/` — Django 设置、URL 路由、`SpatialRouter`（PostGIS 路由）
- `apps/api/v1/` — 接口层：`common/`（BaseViewSet/异常/分页）、`modules/<module>/`（11 模块）、`agent/`（LLM 对话+SSE）
- `apps/agent/` — 逻辑层（app label=`llm`）：`agents/`（6 子智能体注册表）、`tools/`（工具注册表，`allowed_agents` 权限隔离）、`util/`（LLM 客户端/上下文/确认/取消）、`workflow/`（WorkflowTool 流水线）
- `apps/services/` — 11 个算法模块（每模块固定结构：`views.py`/`urls.py`/`serializers.py`/`tasks.py`/`algorithms/algorithm.py`）+ `catalog/`（影像目录，label=`imagery`）
- `apps/foundation/` — 基础设施（label=`core`）：`geo/`（栅格/矢量/光谱/直方图）、`tasks/`（Celery/TaskResult/`task_factory.create_task_and_enqueue` 公共任务工厂）

**旧路径已废弃**：`apps/core` → `apps/foundation`，`apps/imagery` → `apps/services/catalog`。不要在旧路径找文件。

**遗留死代码**：`apps/llm/service.py` 未注册，勿修改。

## 双数据库

| 别名 | 引擎 | 用途 |
|-------|------|------|
| `default` | MySQL | 业务数据（TaskResult、auth、agent 对话） |
| `spatial` | PostGIS | 算法模型数据（11 模块 + imagery 影像目录） |

`config/db_router.py` 的 `SpatialRouter` 按 `SPATIAL_APPS` 路由。测试用简化 `_TestRouter`（只路由 imagery 到 spatial），**不要在测试中用完整 SpatialRouter**（atmos_trace_result 跨库 FK 会报错）。

## 测试命令

```powershell
# 必须带 --settings config.test_settings
python manage.py test apps --settings config.test_settings

# 指定 app / 类 / 方法
python manage.py test apps.foundation.tests.test_api --settings config.test_settings
python manage.py test apps.foundation.tests.test_api.HealthCheckTests --settings config.test_settings
```

测试要点：
- **必须带 `--settings config.test_settings`**：`CELERY_TASK_ALWAYS_EAGER=True` 免 Redis
- `WORKFLOW_ENABLED=False`、`REVIEW_TASK_HOOK=False` 为测试默认（防真实 VLM 调用），需测这些功能时用 `override_settings` + mock `vision_chat`/`chat_completion`
- 若残留 `test_spatial_db`，加 `--noinput` 跳过交互
- GDAL/PROJ 路径在 test_settings 中兜底指向 rasterio 自带 proj_data
- `apps/agent/tests/test_async.py` 需 Redis 且要求无本地 celery worker

## Git 工作流

- **严禁直接在 `main` 分支开发/提交**：先 `git checkout -b <type>/<描述>`
- 提交格式：`<type>(<scope>): <中文描述>`（Conventional Commits，说明用中文）
- `.gitignore` 排除：`**/tests/`、`config/test_settings.py`、`.env`、`settings_local.py`、`*.tif`、`media/`、`result/`

## 开发服务器

```powershell
# Windows 本地：双窗口（或 start_dev.bat）
# 注意：Windows 下必须 --pool=threads（celery 5.4.0 的 billiard spawn 池在 Windows 有
# IPC 信号量缺陷，子进程秒崩 WinError 6/PermissionError 5）；容器/Linux 用默认 prefork 即可
python -m celery -A apps.foundation.tasks.celery:app worker -l info -c 2 --pool=threads --max-tasks-per-child 50
python manage.py runserver
```

Docker 全栈：`docker compose up -d --build`（含 MySQL + PostGIS + Redis + Nginx）。entrypoint.sh 自动等待数据库就绪 + 执行迁移 + collectstatic。

## 关键约束

- **前端弹窗**：所有 `el-dialog` 弹窗组件必须添加 `append-to-body` 属性，确保弹窗挂载到 `document.body` 而非被父容器限制。当前已修复：`ResultNode.vue`、`AiChatNode.vue` 中的人工复核弹窗。
- **依赖层级单向**：api → agent → services → foundation。tools/ 禁止反向依赖 agents/
- **Agent 注册**：`apps/agent/agents/__init__.py` 的 AGENTS 注册表 + AGENT_CHOICES 必须同步，`AppConfig.ready()` fail-fast 校验
- **Tool 注册**：`apps/agent/tools/__init__.py` 的 TOOLS 注册表，按 `allowed_agents` 装配权限
- **算法模块 `run()` 签名**：`(input_paths, bbox, output_dir, output_name, **extra_params)`，在 `algorithms/algorithm.py` 中实现
- **任务创建入口**：`apps/foundation/tasks/task_factory.py:create_task_and_enqueue`（优先解析模块自有 `<module>_task`，勿硬编码通用 `execute_algorithm`）
- **API 无认证**（AllowAny），`DefaultRouter(trailing_slash=False)` 无尾部斜杠
- **无 CI、无 pre-commit、无 Makefile、无 pyproject.toml**
- **文档同步**：每次修改代码/配置后，必须把变更补充写入 `开发文档.md`，不在 CLAUDE.md/AGENTS.md 里补充
- **产出文档同步**：若本次改动属于功能新增/架构/算法/性能优化/技术选型类产出，还须在 `docs/项目构建产出总结.md` 对应章节追加产出记录（做了什么 + 技术方案 + 可量化收益），供简历/实习经验摘取。两者独立定位，并行维护

## LLM 配置（详见 `开发文档.md`）

- 文本链路对 qwen 系列注入 `enable_thinking=false`（`LLM_DISABLE_THINKING`，默认 true）
- VLM 精修：`VECTOR_REFINE_MAX_STEPS=5`、`VECTOR_REFINE_MAX_RENDER_SIDE=1024`
- 审核：`REVIEW_TASK_HOOK=True`（生产自动触发），测试默认 False
- 报告：`REPORT_TASK_HOOK=True`（任务终态自动生成报告）
- Lead `http_request` SSRF 防线：仅公网目标恒生效（`foundation/netguard.py`）；`LEAD_HTTP_ALLOWED_HOSTS`（域名白名单，空=任意公网）、`LEAD_HTTP_ALLOW_WRITE`（false，写方法默认禁用）

## 关键安全约束（/apps 审查修复，详见 `开发文档.md`「安全加固与代码审查修复」）

- 任务创建**唯一入口** `create_task_and_enqueue`（含 attachments 附属文件通道）；模块 views 不覆盖 `process()`
- 对外 URL（callback_url / http_request）一律过 `foundation/netguard.validate_public_url`（仅公网）
- water_auto `huang_*_tif` 掩膜路径仅允许 MEDIA_ROOT 内 .tif/.tiff，禁 `/vsi*`
- `param_gate().resolved=False` 时 `_parse` 必须阻断执行链；review `verdict=None` 一律转用户，不静默通过
