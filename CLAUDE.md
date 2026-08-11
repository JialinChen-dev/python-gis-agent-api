# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## 项目概览

Django + DRF 单体内应用，用于遥感影像处理算法服务（由 FastAPI 迁移到单端口架构）。依赖见 `requirements.txt`（Django 4.2 / DRF 3.15，GDAL、rasterio、geopandas、PyTorch）。文档配套：`AGENTS.md`、`docs/接口测试请求指南.md`（各模块完整参数/参照依赖）、`deploy.md`。

- `config/` — Django 项目配置、URL 路由、数据库路由（`db_router.py`）
- `apps/core/` — 公共库：`BaseViewSet`、`BaseProcessSerializer`、`TaskResult` 模型、Celery 配置、`FileStorage`、异常处理器、分页、多光谱波段映射
- `apps/<module>/` — 11 个算法模块，每个固定结构：`views.py`、`urls.py`、`serializers.py`、`tasks.py`、`algorithms/algorithm.py`

模块清单（均注册在 `SPATIAL_APPS`）：`atmos_trace`、`black_water`、`clip_connectfunc`、`est_ph`、`forest_land_optics`、`leg_ena`、`leg_occupy_land`、`leg_tsm`、`sea_ea`、`vgt_des`、`water_auto`。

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

# Docker 部署
docker compose up -d --build
docker compose exec django python manage.py <command>
```

要点：

- 测试必须带 `--settings config.test_settings`：该配置 `CELERY_TASK_ALWAYS_EAGER=True`（无需 Redis），且两个数据库均指向本地 MySQL（单元测试不需要 PostGIS）。`apps/core/tests/test_async.py` 需要 Redis，不可用时自动跳过。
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
| `spatial` | PostGIS | 11 个算法模块的模型数据 |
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

任务生命周期：

1. `POST process`：文件存 `media/uploads/<task_id>/` → 创建 `TaskResult(status=pending)` → 入队 Celery 任务（多数模块调用自己 `tasks.py` 里的任务，或通用 `apps/core/tasks.py:execute_algorithm`）。
2. Celery 任务以 `run(input_paths, bbox, output_dir, output_name, **extra)` 调用 `apps.<module>.algorithms.algorithm.run()`。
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
- `srcdata/` 存放算法外部参照文件，Docker 挂载为 `/mnt/srcdata`，Windows 本地在 `settings_local.py` 中覆盖为绝对路径。
- 临时文件 TTL：`TEMP_TTL_MINUTES`（默认 1440 分钟 = 24 小时）。

## 设置与部署

- `manage.py` 通过 `python-dotenv` 加载 `.env`；`config/settings_local.py` 覆盖（不提交）。
- Docker：7 个服务 django（gunicorn+uvicorn :8000）、celery_worker、celery_beat、redis、mysql、postgis、nginx（:80）。细节见 `deploy.md`。
