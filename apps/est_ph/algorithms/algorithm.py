import datetime
import logging
import os
from contextlib import redirect_stdout
from typing import Dict, List, Optional

from .Est_pH_S2A import runtask as _runtask

logger = logging.getLogger(__name__)


def run(
    input_paths: List[str],
    bbox: Optional[List[float]] = None,
    output_dir: Optional[str] = None,
    output_name: Optional[str] = None,
) -> Dict[str, str]:
    if output_dir is None:
        output_dir = os.getcwd()
    work_root = output_dir
    if output_name is None:
        ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        output_name = f"Ested_pH_{ts}"

    ts2 = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    output_dir = os.path.join(output_dir, ts2)
    os.makedirs(output_dir, exist_ok=True)

    data = [
        "|".join(input_paths),
        "",
        output_dir,
        [output_name + ".tif"],
        bbox or [],
    ]

    with open(os.devnull, "w") as devnull, redirect_stdout(devnull):
        _runtask(data)

    tif_list = []
    for root, _, files in os.walk(output_dir):
        for f in files:
            if f.endswith("_4326.tif"):
                tif_list.append(os.path.join(root, f))
    if not tif_list:
        raise RuntimeError("输出 TIF 未生成")
    tif_path = max(tif_list, key=os.path.getmtime)
    png_path = tif_path.replace(".tif", ".png")

    json_list = []
    result_root = os.path.dirname(tif_path)
    for f in os.listdir(result_root):
        if f.endswith("_src.geojson"):
            json_list.append(os.path.join(result_root, f))
    json_path = max(json_list, key=os.path.getmtime) if json_list else ""

    logger.info("算法执行完成 tif=%s png=%s geojson=%s", tif_path, png_path, json_path)

    results = {}
    for key, path in [("tif", tif_path), ("png", png_path), ("geojson", json_path)]:
        if isinstance(path, str) and os.path.exists(path):
            ext = os.path.splitext(path)[1]
            dest = os.path.join(work_root, f"est_ph_result{ext}")
            if os.path.abspath(path) != os.path.abspath(dest):
                import shutil
                shutil.copy2(path, dest)
                results[key] = dest
        else:
            results[key] = path
    return results
