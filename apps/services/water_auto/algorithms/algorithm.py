import os
import logging
from typing import Dict, List, Optional

from .algo_chi import compute as compute_chi
from .algo_tss import compute as compute_tss
from .algo_sd import compute as compute_sd
from .algo_wbi import compute as compute_wbi
from .algo_zd import compute as compute_zd
from .algo_huang import compute as compute_huang

logger = logging.getLogger(__name__)


def _validate_mask_path(path, field):
    """掩膜路径防线（serializer 已校验，算法层兜底）：仅 MEDIA_ROOT 下 .tif/.tiff，
    禁 GDAL /vsi* 虚拟路径（防任意文件读取/远程访问）。空值透传（非 HUANG 必需）。"""
    path = (path or "").strip()
    if not path:
        return ""
    if path.lower().startswith("/vsi"):
        raise ValueError(f"{field} 不允许 GDAL 虚拟文件系统路径（/vsi*）")
    from pathlib import Path

    from django.conf import settings as dj_settings

    p = Path(path).resolve()
    media_root = Path(dj_settings.MEDIA_ROOT).resolve()
    if not p.is_relative_to(media_root):
        raise ValueError(f"{field} 仅允许 MEDIA_ROOT 目录内的文件")
    if p.suffix.lower() not in (".tif", ".tiff"):
        raise ValueError(f"{field} 仅允许 .tif/.tiff 文件")
    if not p.is_file():
        raise ValueError(f"{field} 文件不存在: {path}")
    return str(p)

ALGO_MAP = {
    "CHI": compute_chi,
    "TSS": compute_tss,
    "SD": compute_sd,
    "WBI": compute_wbi,
    "ZD": compute_zd,
    "HUANG": compute_huang,
}


def _find_tif_png(task_dir: str) -> Dict[str, str]:
    paths: Dict[str, str] = {}
    tif_candidates: Dict[str, str] = {}
    for root, _, files in os.walk(task_dir):
        for f in files:
            full = os.path.join(root, f)
            if f.endswith("_4326.tif"):
                tif_candidates.setdefault("_4326", full)
            elif f.endswith(".tif") and not f.endswith("_warp.tif"):
                tif_candidates.setdefault("result", full)
            if f.endswith(".png"):
                paths.setdefault("png", full)
            if f.endswith(".geojson"):
                paths.setdefault("geojson", full)
    paths["tif"] = tif_candidates.get("_4326") or tif_candidates.get("result") or ""
    return paths


def run(
    input_paths: List[str],
    algo: str = "CHI",
    bbox: Optional[List[float]] = None,
    output_dir: Optional[str] = None,
    output_name: Optional[str] = None,
    red_band: int = 4,
    nir_band: int = 8,
    min_polygon: int = 500,
    generate_png: bool = True,
    generate_vector: bool = False,
    huang_water_tif: Optional[str] = None,
    huang_vegetation_tif: Optional[str] = None,
    province: Optional[str] = None,
    name: Optional[str] = None,
    refine_vector: Optional[str] = None,
) -> Dict[str, str]:
    out_dir = output_dir or os.getcwd()
    os.makedirs(out_dir, exist_ok=True)
    out_name = (output_name or f"result_{algo.lower()}").rsplit(".", 1)[0] + ".tif"

    input_tif = input_paths[0] if input_paths else ""
    if not input_tif:
        raise ValueError("No input file provided")

    coord_list = bbox if bbox else []
    compute_func = ALGO_MAP.get(algo)
    if not compute_func:
        raise ValueError(f"Unknown algorithm: {algo}")

    kwargs = dict(
        red_band=red_band,
        nir_band=nir_band,
        coord_list=coord_list,
        min_polygon=min_polygon,
        generate_vector=generate_vector,
        generate_png=generate_png,
        province=province or "",
        name=name or "",
        refine_vector=refine_vector or "",
    )
    if algo == "HUANG":
        kwargs["huang_water_tif"] = _validate_mask_path(huang_water_tif, "huang_water_tif")
        kwargs["huang_vegetation_tif"] = _validate_mask_path(huang_vegetation_tif, "huang_vegetation_tif")

    logger.info("water_auto algo=%s input=%s output_dir=%s", algo, input_tif, out_dir)
    compute_func(input_tif, out_dir, out_name, **kwargs)

    result = _find_tif_png(out_dir)

    # 生成含量异常区域 geojson（统计式异常，始终输出）。
    # WBI 结果栅格仅为真值描边叠加，直接用参照真值多边形；其余算法从反演结果栅格统计提取。
    from .anomaly import (
        ANOMALY_DIRECTION,
        generate_abnormal_geojson,
        hab_truth_to_geojson,
    )
    abnormal_path = os.path.join(out_dir, f"{os.path.splitext(out_name)[0]}_abnormal.geojson")
    if algo == "WBI":
        generated = hab_truth_to_geojson(out_dir, abnormal_path)
    else:
        analysis_tif = os.path.join(out_dir, out_name)
        if not os.path.exists(analysis_tif):
            analysis_tif = result.get("tif") or ""
        generated = generate_abnormal_geojson(
            analysis_tif,
            abnormal_path,
            min_polygon=min_polygon,
            direction=ANOMALY_DIRECTION.get(algo, "high"),
        )
    if generated:
        result = _find_tif_png(out_dir)  # 重新扫描以纳入 geojson

    logger.info("water_auto result: %s", result)

    for key, path in list(result.items()):
        if isinstance(path, str) and os.path.exists(path):
            ext = os.path.splitext(path)[1]
            dest = os.path.join(out_dir, f"water_auto_result{ext}")
            if os.path.abspath(path) != os.path.abspath(dest):
                import shutil
                shutil.copy2(path, dest)
                result[key] = dest

    return result
