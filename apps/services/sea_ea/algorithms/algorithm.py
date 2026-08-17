"""algorithm.py — adapter layer for EA.py detection algorithm"""

import io
import logging
import os
import re
import shutil
from contextlib import redirect_stdout
from typing import Dict, List, Optional

logger = logging.getLogger(__name__)


def run(
    input_paths: List[str],
    bbox: Optional[List[float]] = None,
    output_dir: Optional[str] = None,
    output_name: Optional[str] = None,
) -> Dict[str, str]:
    from . import EA

    out_dir = output_dir or os.getcwd()
    os.makedirs(out_dir, exist_ok=True)
    out_name = (output_name or "result").rsplit(".", 1)[0] + ".png"

    coord_list = bbox if bbox else []

    captured = io.StringIO()
    with redirect_stdout(captured):
        from osgeo import gdal
        test_img = gdal.Open(input_paths[0])
        if test_img is None:
            raise RuntimeError(f"cannot open: {input_paths[0]}")
        xsize = test_img.RasterXSize
        ysize = test_img.RasterYSize
        del test_img

        if xsize == 256 and ysize == 256:
            logger.info("single 256x256 image, calling detect()")
            suc_count = EA.detect(input_paths, out_dir, out_name, coord_list)
        else:
            logger.info("large image %dx%d, calling detect_mult()", xsize, ysize)
            suc_count = EA.detect_mult(input_paths, out_dir, out_name, coord_list)

    output = captured.getvalue()

    result = {}
    for line in output.splitlines():
        m = re.search(r'\[result_tif\](.+)', line)
        if m:
            result["tif"] = m.group(1).strip()
        m = re.search(r'\[result_json\](.+)', line)
        if m:
            result["geojson"] = m.group(1).strip()
        m = re.search(r'\[result_png\](.+)', line)
        if m:
            result["png"] = m.group(1).strip()

    logger.info("captured result: %s", result)
    if not result:
        logger.warning(
            "no result files captured from stdout, output was: %s",
            output[:500] if output else "(empty)",
        )

    _ext = {"tif": ".tif", "png": ".png", "geojson": ".geojson"}
    for key, path in list(result.items()):
        if isinstance(path, str) and os.path.exists(path):
            dest = os.path.join(out_dir, f"sea_ea_result{_ext.get(key, os.path.splitext(path)[1])}")
            if os.path.abspath(path) != os.path.abspath(dest):
                shutil.copy2(path, dest)
                result[key] = dest

    return result
