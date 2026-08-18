# Docker 部署文档

## 一、环境要求

| 组件 | 版本要求 |
|------|---------|
| Docker Engine | 24.0+ |
| Docker Compose | 2.20+ |
| 操作系统 | Linux (推荐 Ubuntu 22.04+) |
| 磁盘 | 至少 50GB 可用空间 |

## 二、项目结构

```
api/
├── Dockerfile                    # 应用镜像构建
├── docker-compose.yml            # 服务编排
├── .dockerignore                 # Docker 构建排除
├── .env                          # 环境变量（自行创建，不提交）
├── .env.example                  # 环境变量模板
├── requirements.txt              # Python 依赖
├── nginx.conf                    # Nginx 反向代理配置
├── scripts/
│   ├── entrypoint.sh             # Docker 入口
│   └── wait-for-it.py            # 服务依赖等待
├── config/                       # Django 项目配置
├── apps/                         # 所有功能 App
├── media/                        # 上传/结果文件
├── logs/                         # 日志
└── manage.py                     # Django 管理入口
```

## 三、快速开始

### 3.1 准备环境变量

```bash
cp .env.example .env
# 编辑 .env，修改所有密码和密钥
```

关键配置项：

| 变量 | 说明 | 默认值 |
|------|------|--------|
| `DJANGO_SECRET_KEY` | Django 密钥（生产必改） | — |
| `DJANGO_DEBUG` | 调试模式 | `False` |
| `MYSQL_PASSWORD` | MySQL 密码 | `change_me_mysql` |
| `PG_PASSWORD` | PostGIS 密码 | `change_me_pg` |
| `CELERY_BROKER_URL` | Redis 地址 | `redis://redis:6379/0` |

### 3.2 构建并启动

```bash
# 构建镜像并后台启动所有服务
docker compose up -d --build

# 查看启动日志
docker compose logs -f

# 检查服务状态
docker compose ps
```

### 3.3 验证部署

```bash
# 健康检查（任一模块）
curl http://localhost:80/api/v1/leg_occupy_land/health/

# 预期返回：
# {"status":"ok","service":"leg_occupy_land","version":"2.0"}
```

## 四、服务说明

| 服务名 | 容器名 | 端口映射 | 功能 |
|--------|--------|---------|------|
| `django` | — | 8000 | Gunicorn + Uvicorn WSGI/ASGI 服务 |
| `celery_worker` | — | — | 异步任务执行 |
| `celery_beat` | — | — | 定时任务调度 |
| `redis` | — | 6379 | 消息队列 / 缓存 |
| `mysql` | — | 3306 | 业务数据库 |
| `postgis` | — | 5432 | 空间数据库 |
| `nginx` | — | 80 | 反代 / 静态文件服务 |

### 4.1 Django 服务

- 基于 `python:3.11-slim`，使用 `gunicorn` + `uvicorn workers` 运行
- 4 个 worker 进程，支持 ASGI/WSGI 双模式
- `--max-requests 1200` 防止内存泄漏
- 入口脚本自动等待数据库就绪、执行 migrate、collectstatic

### 4.2 Celery Worker

- 2 个并发进程，`--max-tasks-per-child 50` 防止内存泄漏
- 依赖 Redis 作为 Broker
- 任务超时设置：软限制 4 小时，硬限制 4 小时 5 分钟

### 4.3 Nginx

- 反代所有 `/api/` 和 `/admin/` 请求到 Django
- 直接提供 `/static/` 和 `/media/` 静态文件
- 请求体限制 500MB（与 `MAX_UPLOAD_SIZE_MB` 一致）
- 启用 Gzip 压缩

## 五、常用操作

```bash
# 查看日志
docker compose logs -f django       # Django 日志
docker compose logs -f celery_worker # Worker 日志

# 重启某个服务
docker compose restart django

# 执行 Django 管理命令
docker compose exec django python manage.py createsuperuser

# 进入数据库
docker compose exec mysql mysql -uroot -p$MYSQL_PASSWORD $MYSQL_NAME
docker compose exec postgis psql -U$PG_USER -d $PG_NAME

# 进入容器 shell
docker compose exec django bash

# 停止所有服务
docker compose down

# 停止并删除数据卷（谨慎！会丢失所有数据）
docker compose down -v
```

## 六、数据持久化

| 数据卷 | 挂载点 | 说明 |
|--------|--------|------|
| `media_data` | `/app/media` | 上传文件和算法结果 |
| `static_data` | `/app/static` | Django 静态文件 |
| `mysql_data` | `/var/lib/mysql` | MySQL 数据文件 |
| `postgis_data` | `/var/lib/postgresql/data` | PostGIS 数据文件 |
| `redis_data` | `/data` | Redis 持久化数据 |

所有数据通过 Docker 命名卷管理，`docker compose down` 不会丢失数据。

## 七、扩缩容

### 7.1 调整 Django Worker 数

编辑 `docker-compose.yml` 中 django 服务的 command：

```yaml
command: >
  gunicorn config.wsgi:application
  -w 8              # 改为 8 个 worker
  -k uvicorn.workers.UvicornWorker
  --bind 0.0.0.0:8000
```

公式：`2 * CPU核心数 + 1`

### 7.2 调整 Celery Worker 并发

```yaml
command: celery -A apps.foundation.tasks.celery:app worker -l info -c 4 --max-tasks-per-child 50
```

`-c 4` 表示 4 个并发进程，建议不超过 CPU 核心数的 2 倍。

### 7.3 水平扩展

如需多实例部署：
1. 在 `docker-compose.yml` 中复制 django 服务为 `django-2`（移除 ports 映射）
2. 在 `nginx.conf` upstream 中添加 `server django-2:8000`
3. `docker compose up -d --scale django=3`（需使用 Swarm 或 Compose 扩展字段）

## 八、生产环境 Checklist

- [ ] 修改 `.env` 中的 `DJANGO_SECRET_KEY`（建议 `python -c "import secrets; print(secrets.token_urlsafe(50))"`）
- [ ] 设置 `DJANGO_DEBUG=False`
- [ ] 修改所有数据库密码（MYSQL_PASSWORD、PG_PASSWORD）
- [ ] 配置 `DJANGO_ALLOWED_HOSTS` 为实际域名/IP
- [ ] 配置 `CORS_ALLOWED_ORIGINS` 为实际前端域名
- [ ] 启用 HTTPS（在 Nginx 配置 SSL 证书）
- [ ] 配置日志外部存储（如挂载宿主机目录到 `/app/logs`）
- [ ] 定期备份数据库（mysqldump + pg_dump）

## 九、故障排查

### 9.1 MySQL 连接拒绝

```bash
# 检查 MySQL 是否就绪
docker compose logs mysql

# 手动连接测试
docker compose exec mysql mysqladmin ping -h localhost
```

### 9.2 数据库迁移失败

```bash
# 手动执行迁移
docker compose exec django python manage.py migrate --noinput

# 查看迁移状态
docker compose exec django python manage.py showmigrations
```

### 9.3 Celery 任务不执行

```bash
# 检查 Redis 连接
docker compose exec redis redis-cli ping

# 查看 worker 日志
docker compose logs celery_worker

# 手动发送测试任务
docker compose exec django python -c "
from apps.foundation.tasks.celery import app
r = app.send_task('apps.foundation.tasks.execute.execute_algorithm', args=['hello'])
print(r.id)
"
```

### 9.4 磁盘空间不足

```bash
# 清理未使用的 Docker 资源
docker system prune -af

# 检查各数据卷大小
docker system df -v

# 清理 media 中的临时文件（保留最近 7 天）
docker compose exec django python manage.py cleanup_old_files --days 7
```

## 十、更新部署

```bash
# 拉取最新代码
git pull

# 重新构建并重启
docker compose up -d --build

# 如有新的 migration
docker compose exec django python manage.py migrate --noinput

# 如静态文件有变化
docker compose exec django python manage.py collectstatic --noinput
```
