# AGENTS.md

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
  POST preview                       → 提交前大图即时缩略图（上传单个 TIF，不落盘）
  GET  tasks/<id>                    → 任务状态 + result_files/render_data
  GET  tasks/<id>/download?file=...  → 下载结果文件
  POST cleanup                       → 删除过期的 TaskResult
```

所有 app 使用 `DefaultRouter(trailing_slash=False)` — 注意 **没有尾部斜杠**。

## 上传预览链路（提交前大图缩略图）

- 前端大图（>40MB TIF）在提交前调用 `POST /api/v1/<module>/preview`（multipart 字段 `file`），后端 `BaseViewSet.upload_preview` 用 `apps/core/raster.py:render_thumbnail_with_meta` 在**内存**中降采样生成 JPEG，返回 `{"url": dataURL, "width", "height", "bounds", "ref": null}`（bounds 为 EPSG:4326 `[minlon, minlat, maxlon, maxlat]`，无 CRS 时为 null）
- 大小上限取 `settings.MAX_UPLOAD_SIZE_MB`（与 nginx `client_max_body_size` 对齐），扩展名限 `.tif/.tiff`
- **不落盘、无临时文件残留**；`ref` 字段预留「方案 B」：将来若支持 `file_refs` 引用上传（预览落盘 → process 通过 ref 复用文件、避免大文件二次上传），需同步实现 `process` 对 `file_refs` 的解析与临时文件 TTL 清理，否则前端 `store.js` 会把 `__previewRef` 作为 `file_refs` 提交导致服务端无文件（当前 `ref: null` 时前端走直传，安全）

## API 约定

- 无认证（默认 AllowAny，UNAUTHENTICATED_USER=None）
- 仅返回 JSON（无 Browsable API）
- 错误格式：`{"error": "<detail>", "status_code": N}`
- 分页：`?page=1&page_size=20`（最大 100）
- 文件上传：multipart/form-data，字段名为 `input_files`（同名多文件，无需方括号）
- 允许的扩展名和最大上传大小由各 app 的 serializer 定义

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
