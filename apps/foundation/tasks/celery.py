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
