#!/usr/bin/env bash
set -euo pipefail

echo "==> Django entrypoint starting..."

# --------------------------------------------------
# 1. 等待 MySQL 就绪（最多 60 秒）
# --------------------------------------------------
if [ -n "${MYSQL_HOST:-}" ]; then
  echo "    Waiting for MySQL at ${MYSQL_HOST}:${MYSQL_PORT:-3306} ..."
  for i in $(seq 1 60); do
    if python -c "
import MySQLdb
MySQLdb.connect(
    host='${MYSQL_HOST}',
    port=${MYSQL_PORT:-3306},
    user='${MYSQL_USER:-root}',
    password='${MYSQL_PASSWORD:-}',
)
" 2>/dev/null; then
      echo "    MySQL is ready."
      break
    fi
    echo "    MySQL not ready (attempt $i/60), retrying in 1s..."
    sleep 1
  done
fi

# --------------------------------------------------
# 2. 等待 PostGIS 就绪（最多 60 秒）
# --------------------------------------------------
if [ -n "${PG_HOST:-}" ]; then
  echo "    Waiting for PostGIS at ${PG_HOST}:${PG_PORT:-5432} ..."
  for i in $(seq 1 60); do
    if python -c "
import psycopg2
psycopg2.connect(
    host='${PG_HOST}',
    port=${PG_PORT:-5432},
    dbname='${PG_NAME:-spatial_db}',
    user='${PG_USER:-postgres}',
    password='${PG_PASSWORD:-}',
)
" 2>/dev/null; then
      echo "    PostGIS is ready."
      break
    fi
    echo "    PostGIS not ready (attempt $i/60), retrying in 1s..."
    sleep 1
  done
fi

# --------------------------------------------------
# 3. 数据库迁移
# --------------------------------------------------
echo "==> Running database migrations..."
python manage.py migrate --noinput 2>&1 || echo "    [WARN] migrate failed (may be first run, continuing...)"

# --------------------------------------------------
# 4. 收集静态文件
# --------------------------------------------------
echo "==> Collecting static files..."
python manage.py collectstatic --noinput 2>&1 || true

# --------------------------------------------------
# 5. 执行主命令（gunicorn / celery 等）
# --------------------------------------------------
echo "==> Starting: $@"
exec "$@"
