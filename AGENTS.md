# AGENTS.md

## 文档同步

- **每次代码/配置/流程修改完成后，必须同步更新本文档（AGENTS.md）和全局 `~/.claude/CLAUDE.md`**，确保文档始终反映最新架构与约定。

## 架构

**Django 6.0.7 + DRF 3.15** 单体内应用，用于遥感影像处理。已从 FastAPI 迁移到单端口架构。

- `config/` — Django 项目配置、URL 路由、数据库路由
- `apps/core/` — 公共库（BaseViewSet、BaseProcessSerializer、TaskResult 模型、Celery 配置、存储、异常处理器、分页）
- `apps/<module>/` — 11 个算法模块，每个模块包含：`views.py`、`urls.py`、`serializers.py`、`tasks.py`、`algorithms/algorithm.py`

## 双数据库（MySQL + PostGIS）

| 数据库别名 | 引擎 | 用途 |
|----------|--------|-------|
| `default` | MySQL | 业务数据（core.TaskResult、auth、admin） |
| `spatial` | PostGIS | 算法模型数据（全部 11 个模块） |

通过 `config.db_router.SpatialRouter` 路由。所有 app 模型写入 `spatial` 库；其余数据写入 `default` 库。

## URL 自动发现

`config/urls.py` 自动导入所有 `apps.*.urls` 模块。路由如下：

```
/api/v1/<module_name>/
  GET  health                        → {"status":"ok","service":"<module>"}
  POST process                       → 上传文件、创建 TaskResult、入队 Celery 任务
  GET  tasks/<id>                    → 任务状态 + result_files/render_data
  GET  tasks/<id>/download?file=...  → 下载结果文件
  POST cleanup                       → 删除过期的 TaskResult
```

所有 app 使用 `DefaultRouter(trailing_slash=False)` — 注意 **没有尾部斜杠**。

## API 约定

- 无认证（默认 AllowAny，UNAUTHENTICATED_USER=None）
- 仅返回 JSON（无 Browsable API）
- 错误格式：`{"error": "<detail>", "status_code": N}`
- 分页：`?page=1&page_size=20`（最大 100）
- 文件上传：multipart/form-data，字段名为 `input_files`（同名多文件，无需方括号）
- 允许的扩展名和最大上传大小由各 app 的 serializer 定义

## LLM 扩展：VLM bbox 精细修正（阶段一 A3）

以视觉 VLM（qwen3-vl-flash）为底层、Function Calling 工具循环驱动的粗 bbox 精修，
覆盖全部 11 个算法模块（按模块目标特征检测：水体→NDWI、植被→NDVI，其余视觉兜底）。

- `apps/llm/bbox_agent.py` — `refine_bbox(module, tif_path, coarse_bbox, intent_text)`：
  ReAct 工具循环（get_extent / view_region / measure_feature / finalize_bbox），
  VLM 看完整分辨率渲染图（`apps/core/raster.py:render_overlay`，粗框叠加），
  认定后输出精细 bbox。任何失败/超时/超步 → 熔断回退粗框（红线#2）。
- `apps/core/featuremask.py` — `measure_feature_region()`：本机像素测量（NDWI/NDVI +
  Otsu + grabCut 边缘吸附 + 最大连通域），可选复核工具，v2 特征掩膜数据源。
- 触发：`POST /api/v1/llm/parse` 可带可选 `tif_file`（multipart）→ 解析出粗 bbox 后自动
  精修，响应含 `bbox_refinement`（orig/refined/confidence/actions），前端展示供人工确认。
  前端 `frontend/src/api.js:parseParams` 已改为 multipart 提交，AI 对话解析（AiChatNode）
  自动把已选 TIF 挂到 `tif_file` 触发精修（**受"算法区域精修"开关控制**）；`history/files`
  以 JSON 字符串提交，由 `apps/llm/serializers.py:JsonListField` 还原（兼容原生 list 的 JSON 客户端）。

**前端"算法区域精修"节点（`frontend/src/workflow/nodes/RefineNode.vue`）**：
- 流水线第 4 节点（AiDetectNode 之后、ResultNode 之前），内置 VLM bbox 精修开关，
  **默认开启**，偏好经 `localStorage('bbox_refine_enabled')` 持久化（`store.bboxRefineEnabled`）。
- 开关关闭 → `AiChatNode.send()` 不传 `tif_file` → 后端不触发精修，直接执行。
- 开关开启 → 精修结果在节点内展示 orig→refined + 置信度；`store.submit()` 执行前若
  精修待确认（`store.refineConfirmed=false`），弹 ElMessageBox 三分支：
  **确认使用精修框**（用 refined 执行）/ **放弃精修，用原框**（回退 `orig_bbox` 继续）/
  **关闭取消执行**；`ref.skipped` / `ref.degraded` / `refined==orig` 时无有效精修，按粗框
  继续（熔断精神，不阻断）。
- 执行前门控：开关开启 + 已上传 TIF + 本次会话未做过对话解析（`bboxRefinement` 与
  `parseResult` 均为空）时点"开始执行" → 提示先到对话节点描述需求，不执行。
- 红线#3 修订（用户确认）：本路径允许将**完整分辨率渲染图**上传公网 VLM API；
  原始 TIF 二进制因接口格式限制（image_url 仅收 jpeg/png）仍不直接外发，渲染后发送。
  预检路径 `PRECHECK_MAX_IMAGE_SIDE=512` 不受影响。配置见 settings `BBOX_REFINE_*`。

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
python manage.py test apps.core.tests.test_api --settings config.test_settings
python manage.py test apps.core.tests.test_api.HealthCheckTests --settings config.test_settings
python manage.py test apps.core.tests.test_api.ProcessEndpointTests.test_process_with_valid_file --settings config.test_settings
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
- `apps/core/tasks.py:execute_algorithm` 是通用兜底实现；大多数 app 在 `apps/<module>/tasks.py` 中定义自己的任务
- `apps/core/serializers.py` 中的 `sanitize_filename()` 会清除上传文件名中的路径遍历、空字节和危险字符
- 临时文件 TTL：`TEMP_TTL_MINUTES`（默认 1440 分钟 = 24 小时）
- Dockerfile 中引用的 `scripts/entrypoint.sh` 仓库中尚不存在
- 无 CI 配置、无 pre-commit、无 Makefile、无 pyproject.toml
