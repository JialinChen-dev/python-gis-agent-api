import os
import uuid
import psycopg2
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError


def _get_pg_conn():
    db_config = settings.DATABASES['spatial']
    return psycopg2.connect(
        dbname=db_config['NAME'],
        user=db_config['USER'],
        password=db_config['PASSWORD'],
        host=db_config['HOST'],
        port=int(db_config['PORT']),
    )


class Command(BaseCommand):
    help = "向 PostgreSQL s_features / common_user_vectors 插入多边形数据"

    def add_arguments(self, parser):
        sub = parser.add_subparsers(dest="action", required=True)

        wkt_p = sub.add_parser("wkt", help="插入单个 WKT 多边形")
        wkt_p.add_argument("--province", required=True)
        wkt_p.add_argument("--name", required=True)
        wkt_p.add_argument("--model-type", required=True)
        wkt_p.add_argument("--wkt", required=True)
        wkt_p.add_argument("--uniqid", default=None)

        geojson_p = sub.add_parser("geojson", help="从 GeoJSON 文件批量导入")
        geojson_p.add_argument("--province", required=True)
        geojson_p.add_argument("--name", required=True)
        geojson_p.add_argument("--model-type", required=True)
        geojson_p.add_argument("--file", required=True)

        list_p = sub.add_parser("list", help="列出数据")
        clear_p = sub.add_parser("clear", help="清空两张表")

    def handle(self, *args, **options):
        action = options["action"]
        conn = _get_pg_conn()
        try:
            if action == "wkt":
                self._insert_wkt(conn, options)
            elif action == "geojson":
                self._insert_geojson(conn, options)
            elif action == "list":
                self._list_data(conn)
            elif action == "clear":
                self._clear_data(conn)
        finally:
            conn.close()

    def _insert_wkt(self, conn, options):
        uniqid = options["uniqid"] or str(uuid.uuid4()).replace("-", "")
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO common_user_vectors (uniqid, province, name) VALUES (%s, %s, %s)",
            (uniqid, options["province"], options["name"]),
        )
        cur.execute(
            "INSERT INTO s_features (uniqid, model_type, geom) VALUES (%s, %s, %s)",
            (uniqid, options["model_type"], options["wkt"]),
        )
        conn.commit()
        cur.close()
        self.stdout.write(self.style.SUCCESS(f"插入成功 uniqid={uniqid}"))

    def _insert_geojson(self, conn, options):
        import json
        fp = options["file"]
        if not os.path.exists(fp):
            raise CommandError(f"文件不存在: {fp}")
        with open(fp, encoding="utf-8") as f:
            gj = json.load(f)
        features = gj.get("features", [])
        if not features:
            raise CommandError("GeoJSON 中没有 features")
        cur = conn.cursor()
        count = 0
        for feat in features:
            geom = feat.get("geometry", {})
            gt = geom.get("type")
            if gt == "Polygon":
                wkt = self._coords_to_wkt_polygon(geom["coordinates"])
            elif gt == "MultiPolygon":
                wkt = self._coords_to_wkt_multipolygon(geom["coordinates"])
            else:
                continue
            uniqid = str(uuid.uuid4()).replace("-", "")
            cur.execute(
                "INSERT INTO common_user_vectors (uniqid, province, name) VALUES (%s, %s, %s)",
                (uniqid, options["province"], options["name"]),
            )
            cur.execute(
                "INSERT INTO s_features (uniqid, model_type, geom) VALUES (%s, %s, %s)",
                (uniqid, options["model_type"], wkt),
            )
            count += 1
        conn.commit()
        cur.close()
        self.stdout.write(self.style.SUCCESS(f"从 {fp} 导入 {count} 条记录"))

    def _coords_to_wkt_polygon(self, coords):
        rings = ", ".join(
            "(" + ", ".join(f"{p[0]} {p[1]}" for p in ring) + ")"
            for ring in coords
        )
        return f"POLYGON({rings})"

    def _coords_to_wkt_multipolygon(self, coords):
        polys = ", ".join(
            "(" + ", ".join(
                "(" + ", ".join(f"{p[0]} {p[1]}" for p in ring) + ")"
                for ring in polygon
            ) + ")"
            for polygon in coords
        )
        return f"MULTIPOLYGON({polys})"

    def _list_data(self, conn):
        cur = conn.cursor()
        cur.execute("""
            SELECT cv.uniqid, cv.province, cv.name, sf.model_type,
                   LEFT(sf.geom, 60) AS geom_preview
            FROM common_user_vectors cv
            JOIN s_features sf ON sf.uniqid = cv.uniqid
            ORDER BY cv.province, cv.name
        """)
        rows = cur.fetchall()
        cur.close()
        if not rows:
            self.stdout.write("(空)")
            return
        self.stdout.write(f"{'uniqid':36s} {'province':20s} {'name':20s} {'model_type':20s} geom")
        self.stdout.write("-" * 120)
        for r in rows:
            self.stdout.write(f"{r[0]:36s} {r[1]:20s} {r[2]:20s} {r[3]:20s} {r[4]}")

    def _clear_data(self, conn):
        cur = conn.cursor()
        cur.execute("DELETE FROM s_features")
        cur.execute("DELETE FROM common_user_vectors")
        conn.commit()
        cur.close()
        self.stdout.write(self.style.WARNING("已清空两张表"))
