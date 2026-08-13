import logging
import os
import shutil
from typing import Dict, List, Optional

from django.conf import settings

from .pipeline import run_pipeline

logger = logging.getLogger(__name__)


def get_pg_config():
    db = settings.DATABASES["spatial"]
    return {
        "host": db["HOST"],
        "port": db["PORT"],
        "dbname": db["NAME"],
        "user": db["USER"],
        "password": db["PASSWORD"],
    }


def run(
    tif_path: str,
    province: str,
    work_dir: str,
    bbox: Optional[List[float]] = None,
    refine_vector: Optional[str] = None,
) -> Dict[str, str]:
    if not province:
        raise ValueError("水资源过度开发检测必须提供 province（用于查询河流参照矢量）")
    os.makedirs(work_dir, exist_ok=True)
    db_config = get_pg_config()
    result = run_pipeline(
        tif_path=tif_path,
        province=province,
        work_dir=work_dir,
        db_config=db_config,
        bbox=bbox,
        refine_vector=refine_vector,
    )
    _ext = {"geojson_path": ".geojson", "shp_path": ".shp"}
    for key, path in list(result.items()):
        if isinstance(path, str) and os.path.exists(path):
            dest = os.path.join(work_dir, f"clip_connectfunc_result{_ext.get(key, os.path.splitext(path)[1])}")
            if os.path.abspath(path) != os.path.abspath(dest):
                shutil.copy2(path, dest)
                result[key] = dest
    return result
