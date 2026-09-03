-- ============================================================
-- 数据库初始化脚本（rs-api-v2）
-- 两个库：
--   1. default   -> MySQL   rsdb        （业务数据：TaskResult、auth、agent 对话）
--   2. spatial   -> PostGIS spatial_db  （算法模型数据：11 模块 + imagery 影像目录）
--
-- 使用方式：
--   MySQL：
--     mysql -h <host> -P 3306 -u root -p < scripts/init_databases.sql
--   PostGIS（脚本是纯 SQL，psql 可一次执行）：
--     psql -h <host> -p 5432 -U postgres -f scripts/init_databases.sql
--
-- 注意：账号密码通过环境变量注入应用（MYSQL_* / PG_*），本脚本仅建库建扩展，
--       如需独立账号请自行追加 CREATE USER / GRANT 语句。
-- ============================================================

-- ------------------------------------------------------------
-- 1. MySQL 业务库（default）
-- ------------------------------------------------------------
CREATE DATABASE IF NOT EXISTS `rsdb`
  DEFAULT CHARACTER SET utf8mb4
  DEFAULT COLLATE utf8mb4_unicode_ci;

-- ------------------------------------------------------------
-- 2. PostGIS 空间库（spatial）
--    需已安装 PostGIS 扩展（Windows 安装包 / Docker postgis/postgis 镜像均自带）
-- ------------------------------------------------------------
CREATE DATABASE spatial_db
  WITH ENCODING = 'UTF8'
       TEMPLATE = template0;

-- 以下语句需连接到 spatial_db 执行：
--   psql -h <host> -p 5432 -U postgres -d spatial_db -c "<语句>"
\connect spatial_db

-- 核心 PostGIS 扩展
CREATE EXTENSION IF NOT EXISTS postgis;

-- 常用配套扩展（可选，按需保留）
CREATE EXTENSION IF NOT EXISTS postgis_topology;
CREATE EXTENSION IF NOT EXISTS "uuid-ossp";

-- 验证
SELECT postgis_version();
