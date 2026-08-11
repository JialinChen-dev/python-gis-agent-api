import psycopg2
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError


def _get_pg_conn():
    cfg = settings.DATABASES["spatial"]
    return psycopg2.connect(
        dbname=cfg["NAME"],
        user=cfg["USER"],
        password=cfg["PASSWORD"],
        host=cfg["HOST"],
        port=int(cfg["PORT"]),
        options="-c client_encoding=UTF8",
    )


class Command(BaseCommand):
    help = "为 s_features 创建空间索引（表达式 GIST）与 model_type btree 索引，幂等"

    def handle(self, *args, **options):
        conn = _get_pg_conn()
        conn.autocommit = True
        cur = conn.cursor()
        try:
            # 1) 表达式 GIST 空间索引（ST_Intersects 走索引，仅返回相交行）
            #    注意：查询端必须保持 `ST_SetSRID(geom::geometry, 4326)` 字面量不变，否则索引不命中。
            cur.execute("""
                SELECT 1 FROM pg_indexes
                WHERE schemaname='public' AND tablename='s_features' AND indexname='s_features_geom_gix'
            """)
            if cur.fetchone():
                self.stdout.write(self.style.SUCCESS("s_features_geom_gix 已存在，跳过"))
            else:
                try:
                    cur.execute(
                        "CREATE INDEX s_features_geom_gix ON s_features "
                        "USING GIST (ST_SetSRID(geom::geometry, 4326))"
                    )
                    self.stdout.write(self.style.SUCCESS("已创建 s_features_geom_gix（表达式 GIST）"))
                except Exception as e:
                    # 失败原因通常是存在无法解析为 geometry 的 WKT 行（text→geometry 会抛错）。
                    # 不要静默回退到生成列：生成列同样要求 WKT 合法，且 7 处查询未改用 geom_g 会"伪成功"。
                    raise CommandError(
                        f"表达式 GIST 索引创建失败（通常因 s_features 存在非法 WKT 行）：\n{e}\n"
                        "处理方式：\n"
                        "  1) 清理非法行后重跑本命令；或\n"
                        "  2) 手动 `ALTER TABLE s_features ADD COLUMN geom_g geometry "
                        "GENERATED ALWAYS AS (ST_SetSRID(geom::geometry,4326)) STORED;` "
                        "+ `CREATE INDEX ... USING GIST (geom_g);`，并把 7 处查询的 "
                        "`ST_SetSRID(sf.geom::geometry,4326)` 改为 `sf.geom_g`。"
                    )

            # 2) model_type btree（WHERE 过滤）
            cur.execute("""
                SELECT 1 FROM pg_indexes
                WHERE schemaname='public' AND tablename='s_features' AND indexname='s_features_model_type_ix'
            """)
            if cur.fetchone():
                self.stdout.write(self.style.SUCCESS("s_features_model_type_ix 已存在，跳过"))
            else:
                cur.execute("CREATE INDEX s_features_model_type_ix ON s_features USING btree (model_type)")
                self.stdout.write(self.style.SUCCESS("已创建 s_features_model_type_ix"))

            # 3) 空/空串 WKT 检查（不做 ::geometry 转换，避免非法 WKT 让诊断本身崩溃）
            cur.execute(
                "SELECT count(*) FROM s_features WHERE geom IS NULL OR btrim(geom) = ''"
            )
            empty = cur.fetchone()[0]
            if empty:
                self.stdout.write(self.style.WARNING(f"存在 {empty} 行为空 WKT（ST_Intersects 不命中）"))
            else:
                self.stdout.write(self.style.SUCCESS("s_features 无空 WKT 行"))
        finally:
            cur.close()
            conn.close()
