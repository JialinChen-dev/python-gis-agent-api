import os
from dotenv import load_dotenv
from celery import Celery

# override=True：同 manage.py——确保 .env 真源覆盖环境里可能存在的空 LLM_* 变量
load_dotenv(override=True)
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

if os.name == "nt":
    os.environ.setdefault("FORKED_BY_MULTIPROCESSING", "1")

    # Windows 本地常见旧版 Redis（5.x）不支持 RESP3（HELLO 命令），而 redis-py>=7 默认
    # 使用 RESP3，导致每次新建连接都报 "unknown command HELLO" 并重试（~2s 损耗）。
    # 在 Windows 上强制 kombu 的 Redis 连接池使用 RESP2 协议，老 Redis 秒连可用。
    # 注：Docker/Linux 的 redis:7 支持 RESP3，不受该补丁影响（协议仍可协商）。
    try:
        import redis as _redis_lib  # noqa: PLC0415
        from kombu.transport import redis as _kombu_redis  # noqa: PLC0415

        if tuple(int(x) for x in _redis_lib.__version__.split(".")[:2]) >= (7, 0):
            _orig_connparams = _kombu_redis.Channel._connparams

            def _connparams_resp2(channel, *args, **kwargs):
                params = _orig_connparams(channel, *args, **kwargs)
                params.setdefault("protocol", 2)
                return params

            _kombu_redis.Channel._connparams = _connparams_resp2
    except Exception:
        pass

app = Celery("remote_sensing")
app.config_from_object("django.conf:settings", namespace="CELERY")
app.autodiscover_tasks()

# Windows 默认强制 threads 池：celery 5.4.0 的 billiard spawn/prefork 池在 Windows 有
# IPC 信号量缺陷，子进程收到任务即崩（WinError 6 句柄无效 / PermissionError 5），
# celery 5.5+ 才修复；threads 池不经过进程 IPC，实测任务执行正常。CLI 未显式传 --pool
# 时读取 conf.worker_pool 兜底（celery 5.4 bin/worker.py 的默认池回退键），
# 裸命令 `celery -A ... worker` 在 Windows 直接可用；容器/Linux 不受影响。
if os.name == "nt":
    app.conf.worker_pool = "threads"
