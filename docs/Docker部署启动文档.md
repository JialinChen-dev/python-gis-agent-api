# Docker 部署启动文档

> 适用对象：`python-gis-agent-api`（Django 4.2 + DRF 遥感影像处理算法服务）
> 编排文件：`docker-compose.yml`（7 个服务）｜镜像构建：`Dockerfile`（python:3.11-slim 双阶段）
> 更新时间：2026-09-04

---

## 1. 架构总览

| 服务 | 镜像/构建 | 端口（宿主机） | 职责 |
|------|-----------|---------------|------|
| `django` | 本地构建（Dockerfile） | 8000 | API 服务：gunicorn + uvicorn worker，4 进程 |
| `celery_worker` | 本地构建 | 无 | 异步任务执行（11 个遥感算法、LLM 编排、审核/报告链） |
| `celery_beat` | 本地构建 | 无 | 定时任务调度（DatabaseScheduler，走 MySQL） |
| `mysql` | mysql:8.0 | 3306 | 业务库（default：TaskResult、auth、agent 对话） |
| `postgis` | postgis/postgis:15-3.3 | 5432 | 空间库（spatial：11 模块算法数据 + imagery 影像目录） |
| `redis` | redis:7-alpine | 6379 | Celery broker（db0）+ result backend（db1） |
| `nginx` | nginx:1.25-alpine | 80 | 反向代理 + 静态/媒体文件服务 |

**启动顺序**：mysql/postgis（健康检查）→ django → celery_worker / celery_beat / nginx。

**持久化命名卷**（`docker compose down` 不删除）：

| 卷 | 内容 |
|------|------|
| `mysql_data` | MySQL 数据文件 |
| `postgis_data` | PostGIS 数据文件 |
| `redis_data` | Redis RDB/AOF |
| `media_data` | 用户上传影像 / 算法结果文件（django、celery_worker、nginx 共享） |
| `static_data` | collectstatic 静态文件（django、nginx 共享） |

---

## 2. 前置条件

```powershell
# 检查 Docker 版本（需 Docker Engine 20.10+ / Docker Desktop 4.x，Compose V2）
docker version
docker compose version
```

- **Linux 服务器**：安装 `docker-ce` + `docker-compose-plugin` 即可
- **Windows 本机**：需 Docker Desktop（WSL2 后端）；本项目的 celery Windows 进程池缺陷只在**宿主机直跑**时存在，容器内（Linux）不受影响
- **磁盘**：镜像约 3~4 GB（含 PyTorch CPU 版），建议预留 10 GB

**算法参照数据（重要）**：`docker-compose.yml` 将项目根目录的 `./srcdata` 挂载为容器内 `/mnt/srcdata`，water_auto 等算法的水体掩膜/水华真值 shp/模型权重均从此读取。该目录**不在 git 仓库内**，部署前必须准备：

```
srcdata/
├── 课题二测试数据/水生态破坏/大范围/五参数/waterbody.tif   # WATER_AUTO_WATERBODY_PATH
├── model_data/Water_Auto/shuihua/zsz/HAB_visual.shp        # WATER_AUTO_HAB_SHP_PATH
└── ...（其余模块参照数据）
```

若暂无数据，服务仍可启动，但涉及参照文件的算法任务会失败。

---

## 3. 配置修改（部署前必做）

### 3.1 创建 .env

```bash
# Linux
cp .env.example .env
# Windows PowerShell
Copy-Item .env.example .env
```

`.env` 不入 git（已在 .gitignore），含全部密钥与口令。

### 3.2 必改配置清单

| 配置项 | 位置 | 必改 | 说明 |
|--------|------|:----:|------|
| `DJANGO_SECRET_KEY` | .env | ✅ | 换成随机长字符串（`python -c "import secrets; print(secrets.token_urlsafe(50))"` 生成） |
| `DJANGO_ALLOWED_HOSTS` | .env | ✅ | 加上服务器 IP/域名，如 `localhost,127.0.0.1,nginx,你的域名`（容器内健康检查走 localhost） |
| `MYSQL_NAME` / `MYSQL_USER` / `MYSQL_PASSWORD` | .env | ✅ | 业务库名/用户/密码；**该用户由 mysql 容器首次启动时自动创建** |
| `MYSQL_ROOT_PASSWORD` | .env | ✅ | MySQL root 密码（见 3.3，compose 需要补一行传递） |
| `PG_NAME` / `PG_USER` / `PG_PASSWORD` | .env | ✅ | 空间库（postgis 容器首次启动时以 POSTGRES_* 初始化） |
| `FOREST_LAND_OPTICS_DB_PASSWORD` | .env | 视情况 | forest_land_optics 外部 PostGIS 库密码（host/端口默认指向远端 117.50.164.132:5433，不通则该模块不可用） |
| `LLM_API_KEY` | .env | ✅ | OpenAI 兼容接口 key（如 DashScope）；**留空时 LLM 解析接口返回"未配置"，算法功能不受影响** |
| `LLM_EMBEDDING_API_KEY` | .env | 视情况 | RAG 知识库问答用；不用 RAG 可留空 |
| `LLM_VISION_API_KEY` / `LLM_VISION_BASE_URL` | .env | 视情况 | 视觉链路独立 key；留空自动回退 `LLM_API_KEY` |
| `REDIS_HOST` / `CELERY_BROKER_URL` | .env | ❌ | 保持默认（`redis` 服务名 / `redis://redis:6379/0`），compose 已显式注入 |
| `MYSQL_HOST` / `PG_HOST` | .env | ❌ | 保持默认（`mysql` / `postgis`），compose 已显式注入 |

**模型相关建议保持的默认值**（已按实测优化）：
`LLM_DISABLE_THINKING=true`（qwen 文本链路关思考提速）、`LLM_VISION_DISABLE_THINKING=true`、`VECTOR_REFINE_MODEL=qwen3-vl-plus`（勾画精修，非思考版高 QPM）、`REVIEW_MODEL=qwen3-vl-plus`、`REPORT_MODEL=qwen3-vl-plus`（审核/报告 VLM 高 QPM 低延迟）。`.env.example` 中这三个模型已注释为可选覆盖，生产建议显式写上。

### 3.3 docker-compose.yml 需补一行（MySQL root 密码）

当前 compose 的 mysql 服务 environment 中**没有传递 root 密码**，而 mysql:8.0 镜像在**首次初始化**（`mysql_data` 卷为空）时强制要求 root 密码，否则容器报错退出：

```
ERROR: Database is uninitialized and superuser password is not specified.
```

在 `docker-compose.yml` 的 `mysql.services.environment` 段**补回一行**：

```yaml
  mysql:
    image: mysql:8.0
    environment:
      MYSQL_ROOT_PASSWORD: ${MYSQL_ROOT_PASSWORD}   # ← 补这一行（root 密码，来自 .env）
      MYSQL_DATABASE: ${MYSQL_NAME}
      MYSQL_USER: ${MYSQL_USER}
      MYSQL_PASSWORD: ${MYSQL_PASSWORD}
```

> 若接手的是**已有数据卷**的旧环境（root 密码此前已初始化），此行可省略；但新机器/新卷必须加。

### 3.4 srcdata 与 nginx.conf

- `./srcdata` → 容器 `/mnt/srcdata`：算法参照数据目录（见第 2 节），必须存在于项目根
- `./nginx.conf` → 容器 `/etc/nginx/nginx.conf`：仓库内已有，无需修改；Nginx 将 `http://宿主机:80/` 反代到 django:8000，并直接服务 `/static/`、`/media/`

---

## 4. 启动

### 4.1 构建并启动（首次部署）

```bash
cd /path/to/api-v2

# 构建镜像并后台启动全部服务（首次构建约 10~20 分钟，主要耗时在 GDAL 编译与 torch 下载）
docker compose up -d --build
```

`django` 容器的 entrypoint（`scripts/entrypoint.sh`）会自动执行：

1. 等待 MySQL 就绪（最多 60 秒重试）
2. 等待 PostGIS 就绪（最多 60 秒重试）
3. `python manage.py migrate --noinput`（自动建表）
4. `python manage.py collectstatic --noinput`（静态文件落 static_data 卷）
5. `exec` 主命令（gunicorn / celery）

> migrate 首次可能打印 `[WARN] migrate failed`——因为 PostGIS 尚未完成扩展初始化，entrypoint 不阻断、gunicorn 起来后请求会再次触发迁移逻辑；若持续失败看日志排查（见第 6 节）。

### 4.2 查看启动状态

```bash
# 全部服务状态（关注 STATUS 是否 Up (healthy)）
docker compose ps

# 跟踪 django 启动日志（看到 "Starting: gunicorn ..." 即 entrypoint 完成）
docker compose logs -f django

# celery worker 日志（看到 "celery@<host> ready." 即就绪）
docker compose logs -f celery_worker
```

### 4.3 验证部署

```bash
# 1. 健康检查（django healthcheck 同款端点，预期 HTTP 200）
curl http://localhost:8000/api/v1/leg_occupy_land/health/

# 2. 经 Nginx 访问（预期同样 200）
curl http://localhost/api/v1/leg_occupy_land/health/

# 3. 数据库连通（进入容器跑 Django 检查）
docker compose exec django python manage.py check --database default
docker compose exec django python manage.py check --database spatial

# 4. Celery 队列连通
docker compose exec django python -c "from apps.foundation.tasks.celery import app; print(app.control.inspect().ping())"
```

---

## 5. 日常运维命令

```bash
# --- 查看日志 ---
docker compose logs -f                        # 全部服务
docker compose logs -f django                 # 单服务
docker compose logs --tail=200 celery_worker  # 最近 200 行

# --- 重启 ---
docker compose restart django                 # 单服务重启
docker compose restart celery_worker celery_beat

# --- 代码更新后重建（项目代码以卷挂载 /app 热更新，改 .py 一般无需重建；
#     改 requirements.txt / Dockerfile / 依赖类代码才需要 --build） ---
docker compose up -d --build django celery_worker celery_beat

# --- 只重建并替换单个服务 ---
docker compose up -d --build celery_worker

# --- 手动执行迁移 / 建超级用户 ---
docker compose exec django python manage.py migrate --noinput
docker compose exec django python manage.py createsuperuser

# --- 进入容器排查 ---
docker compose exec django bash
docker compose exec celery_worker bash

# --- 停止 / 启动 ---
docker compose stop                           # 停止全部（保留容器）
docker compose start                          # 恢复
docker compose down                           # 删除容器+网络，保留数据卷（数据不丢）
docker compose down -v                        # ⚠️ 连数据卷一起删除（数据库数据全清，慎用！）
```

---

## 6. 常见问题（FAQ）

### 6.1 mysql 容器反复重启：`superuser password is not specified`

**原因**：首次初始化时未传 `MYSQL_ROOT_PASSWORD`（见 3.3）。
**解决**：compose 补该行 + `.env` 设置 `MYSQL_ROOT_PASSWORD`，然后 `docker compose up -d --force-recreate mysql`。若卷已被半初始化污染，`docker compose down -v` 清卷重来（会删库）。

### 6.2 端口被占用（8000 / 3306 / 5432 / 6379 / 80）

宿主机已有 MySQL/PostGIS/Redis 占端口时，改 `docker-compose.yml` 对应 `ports` 映射为非常用端口（如 `"13306:3306"`），**容器内部通信走服务名不受影响**；不对外暴露的服务可直接删掉 `ports` 段。

### 6.3 migrate 报 `relation "app_label_model" already exists` 或 PostGIS 扩展缺失

空间库需要 postgis 扩展（postgis/postgis 镜像自带，但跨库应用迁移需在业务库中建扩展）：

```bash
docker compose exec postgis psql -U $PG_USER -d $PG_NAME -c "CREATE EXTENSION IF NOT EXISTS postgis;"
```

### 6.4 celery worker 起得来、任务收不到

1. `docker compose logs celery_worker` 确认 `ready.`
2. 确认 `.env` 的 `CELERY_BROKER_URL=redis://redis:6379/0`（服务名 `redis`，容器内不能写 localhost）
3. `docker compose exec django python -c "from apps.foundation.tasks.celery import app; print(app.control.inspect().ping())"` 应返回 pong

### 6.5 GDAL 相关报错（`OSError: libgdal.so.x` / 版本不匹配）

镜像内 GDAL 系统库为 3.6.x（Debian bookworm），Python 绑定按 `requirements.txt` 的 `GDAL==3.6.2` 编译，两者已对齐。若自行升级 `requirements.txt` 中 GDAL 版本，必须同步改 `Dockerfile` 的 `ENV GDAL_VERSION`，且版本需与 `python:3.11-slim` 所装 `libgdal-dev` 一致（可在构建日志中确认），否则绑定编译失败。

### 6.6 算法任务失败：找不到参照文件

`/mnt/srcdata` 为空（见第 2 节）。确认项目根 `srcdata/` 已放置数据且 `WATER_AUTO_*` 路径与实际文件对得上（改 `.env` 后需 `docker compose restart django celery_worker` 生效）。

### 6.7 上传大文件失败（413 / 超时）

- Django `MAX_UPLOAD_SIZE_MB=500`（.env）
- Nginx 默认 `client_max_body_size 1m`——上传走 8000 直连或调大 `nginx.conf` 的 `client_max_body_size 500m;`

---

## 7. Windows 本机开发 vs 容器部署差异速查

| 事项 | Windows 宿主机直跑 | Linux 容器（本文档） |
|------|-------------------|---------------------|
| celery 进程池 | 必须 threads（`conf.worker_pool="threads"` 自动兜底，代码内 `os.name=="nt"` 守卫） | 默认 prefork，无需任何改动 |
| GDAL 安装 | 手动装 cgohlke wheel（3.9.2 cp311） | 镜像内编译 3.6.2，自动 |
| PROJ 数据路径 | `config/settings_local.py` 中 `osr.SetPROJSearchPaths`（中文路径缺陷规避） | 镜像 `PROJ_LIB=/usr/share/proj`，自动 |
| 依赖文件 | `.venv311`（requirements.txt）/ `.venv313`（requirements-py313.txt） | requirements.txt |
| 数据库 | 本机自装/远程 | compose 内 mysql + postgis 容器 |

---

## 8. 一分钟速查（TL;DR）

```bash
# 1. 准备配置
cp .env.example .env && vim .env        # 改 SECRET_KEY/库密码/LLM key/ALLOWED_HOSTS
vim docker-compose.yml                  # mysql 段补 MYSQL_ROOT_PASSWORD 行（首次部署必须）
mkdir -p srcdata                        # 放入算法参照数据

# 2. 构建启动
docker compose up -d --build

# 3. 验证
docker compose ps
curl http://localhost/api/v1/leg_occupy_land/health/

# 4. 日常
docker compose logs -f django           # 看日志
docker compose restart celery_worker    # 重启
docker compose down                     # 停止（数据保留）
```
