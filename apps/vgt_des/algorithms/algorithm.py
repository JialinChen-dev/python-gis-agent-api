import io
import os
import re
import shutil
from contextlib import redirect_stdout
from typing import List, Optional, Dict

from .Veg_des_S2A import runtask as _runtask, indextask as _indextask


def run(
    input_paths: List[str],
    bbox=None,
    output_dir: Optional[str] = None,
    output_name: Optional[str] = None,
    grass_path: Optional[str] = None,
    areaname: Optional[str] = None,
    province: Optional[str] = None,
    algo: str = "runtask",
    refine_vector: Optional[str] = None,
) -> Dict[str, str]:
    if isinstance(bbox, str):
        bbox = [float(x) for x in bbox.split(",")]
    out_dir = output_dir or os.getcwd()
    os.makedirs(out_dir, exist_ok=True)

    data = [
        "|".join(input_paths),
        "",
        out_dir,
        [(output_name or "result").rsplit(".", 1)[0] + ".tif"],
        bbox or [],
        bool(grass_path),
        province or "",
        areaname or "",
        "false",
        refine_vector,
    ]

    captured = io.StringIO()
    with redirect_stdout(captured):
        if algo == "indextask":
            _indextask(data)
        else:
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
        result["status"] = "completed"

    _ext = {"tif": ".tif", "png": ".png", "geojson": ".geojson"}
    for key, path in list(result.items()):
        if isinstance(path, str) and os.path.exists(path):
            dest = os.path.join(out_dir, f"vgt_des_result{_ext.get(key, os.path.splitext(path)[1])}")
            if os.path.abspath(path) != os.path.abspath(dest):
                shutil.copy2(path, dest)
                result[key] = dest

    return result
