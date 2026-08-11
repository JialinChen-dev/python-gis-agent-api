import redis.connection as _redis_conn


_original_pool_init = _redis_conn.ConnectionPool.__init__


def _patched_pool_init(self, *args, **kwargs):
    if kwargs.get("protocol") is None or kwargs.get("protocol") == 3:
        kwargs["protocol"] = 2
    return _original_pool_init(self, *args, **kwargs)


_redis_conn.ConnectionPool.__init__ = _patched_pool_init
