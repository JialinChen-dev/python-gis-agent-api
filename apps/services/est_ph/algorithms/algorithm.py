import datetime
import io
import logging
import os
import re
import shutil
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
    out_dir = output_dir or os.getcwd()
    os.makedirs(out_dir, exist_ok=True)

    if output_name is None:
        ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        output_name = f"Ested_pH_{ts}"

    data = [
        "|".join(input_paths),
        "",
        out_dir,
        [output_name + ".tif"],
        bbox or [],
    ]

    captured = io.StringIO()
    with redirect_stdout(captured):
        _runtask(data)

    output = captured.getvalue()

    result = {}
    patterns = {
        "tif": r"\[result_tif\](.+)",
        "png": r"\[result_png\](.+)",
        "geojson": r"\[result_json\](.+)",
    }
    for key, pattern in patterns.items():
        match = re.search(pattern, output)
        if match:
            result[key] = match.group(1).strip()

    if not result:
        tif_list = []
        for root, _, files in os.walk(out_dir):
            for f in files:
                if f.endswith("_4326.tif"):
                    tif_list.append(os.path.join(root, f))
        if not tif_list:
            raise RuntimeError("输出 TIF 未生成")
        tif_path = max(tif_list, key=os.path.getmtime)
        result["tif"] = tif_path
        png_path = tif_path.replace(".tif", ".png")
        if os.path.exists(png_path):
            result["png"] = png_path
        for f in os.listdir(os.path.dirname(tif_path)):
            if f.endswith("_src.geojson"):
                result["geojson"] = os.path.join(os.path.dirname(tif_path), f)
                break

    logger.info("算法执行完成 result=%s", result)

    _ext = {"tif": ".tif", "png": ".png", "geojson": ".geojson"}
    for key, path in list(result.items()):
        if isinstance(path, str) and os.path.exists(path):
            dest = os.path.join(out_dir, f"est_ph_result{_ext.get(key, os.path.splitext(path)[1])}")
            if os.path.abspath(path) != os.path.abspath(dest):
                shutil.copy2(path, dest)
                result[key] = dest

    return result
