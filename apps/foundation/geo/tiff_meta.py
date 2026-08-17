"""TIF 元数据读取（阶段零：数据质量预检 / 智能大气校正选型的输入）。

纯函数、无 Django 依赖（与 raster.py 同风格）：读一个 TIF 的完整元数据，
供视觉预检 prompt 构造、大气校正选型、替代影像推荐使用。任何失败返回 None，
由调用方决定（预检中对「无法读取的 TIF」视为客户端文件问题，直接 400）。
"""
import logging
from pathlib import Path

import rasterio

from .raster import tif_bounds_4326
from .spectral import get_spectral_bands

logger = logging.getLogger(__name__)

# 传感器家族标签（与 get_spectral_bands 的波段数口径对齐）
_SENSOR_FAMILY_BY_COUNT = {
    12: "Sentinel-2", 11: "Landsat-8/9", 4: "GF-PMS", 3: "GF-3band",
}

# 太阳天顶角探测键（不同产品 tag 命名差异大）：显式天顶角 / 高度角（转天顶）两族
_SOLAR_ZENITH_KEYS = ("Solar_Zenith", "MEAN_SOLAR_ZENITH", "SOLAR_ZENITH_ANGLE", "SOLAR_ZENITH")
_SUN_ELEVATION_KEYS = ("SUN_ELEVATION", "MEAN_SUN_ELEVATION")

# 响应只透出常用安全 tag（防自定义 tag 携带敏感内容/prompt 注入面扩大）
_SAFE_TAG_KEYS = (
    "SENSOR", "SPACECRAFT_NAME", "PLATFORM", "PRODUCT_TYPE",
    "CLOUD_COVER", "CLOUD_COVERAGE_ASSESSMENT",
) + _SOLAR_ZENITH_KEYS + _SUN_ELEVATION_KEYS


def _to_float(value):
    """把 tags 里的字符串/数值统一转 float；失败返回 None。"""
    if value is None or value == "":
        return None
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return None


def _sensor_family(count):
    """按波段数识别传感器家族与波段映射；未知/高光谱返回对应标签不抛错。

    高光谱（≥30 波段）与 rules.py 的 FLAASH 选型阈值对齐，无标准多光谱波段映射。
    """
    if count >= 30:
        return "hyperspectral", None
    try:
        bands = get_spectral_bands(count)
    except ValueError:
        logger.info("tiff_meta: 未知波段数 %s，family=unknown", count)
        return "unknown", None
    family = next((f for n, f in _SENSOR_FAMILY_BY_COUNT.items() if count >= n), "unknown")
    return family, bands


def _collect_tag_candidates(src):
    """合并默认 tag + XML 命名空间 tag（S2 等产品的太阳角常在 XML 中）。"""
    tags = dict(src.tags())
    try:
        for k, v in dict(src.tags(ns="xml")).items():
            tags.setdefault(k, v)
    except Exception:
        logger.info("tiff_meta: 读取 XML 命名空间 tags 失败，忽略", exc_info=True)
    return tags


def _extract_solar_zenith(src):
    """多 key 探测太阳天顶角（度）。显式天顶角优先；高度角转天顶；模糊匹配兜底。"""
    candidates = _collect_tag_candidates(src)
    for key in _SOLAR_ZENITH_KEYS:
        val = _to_float(candidates.get(key))
        if val is not None:
            return val
    for key in _SUN_ELEVATION_KEYS:
        val = _to_float(candidates.get(key))
        if val is not None:
            return round(90.0 - val, 2)
    for key, val in candidates.items():
        if "ZENITH" in str(key).upper():
            v = _to_float(val)
            if v is not None:
                return v
    return None


def read_tif_metadata(src_path: str):
    """读取 TIF 完整元数据；失败（不存在/非 GeoTIFF/损坏）返回 None。

    返回结构（不含 path，避免响应中泄露服务器路径；tags 仅白名单常用安全键）：
      filename / file_size / width / height / count / dtype / driver
      crs / bounds(原生 CRS) / bounds_4326 / nodata / solar_zenith / tags / sensor{family, bands}
    """
    try:
        with rasterio.open(src_path) as src:
            count = src.count
            family, bands = _sensor_family(count)
            crs = src.crs.to_string() if src.crs is not None else None
            all_tags = _collect_tag_candidates(src)
            return {
                "filename": Path(src_path).name,
                "file_size": _safe_file_size(src_path),
                "width": src.width,
                "height": src.height,
                "count": count,
                "dtype": src.dtypes[0] if src.dtypes else None,
                "driver": src.driver,
                "crs": crs,
                "bounds": [float(v) for v in src.bounds],
                "bounds_4326": tif_bounds_4326(src_path),
                "nodata": _to_float(src.nodata),
                "solar_zenith": _extract_solar_zenith(src),
                "tags": {k: v for k, v in all_tags.items() if k in _SAFE_TAG_KEYS},
                "sensor": {
                    "family": family,
                    "bands": bands,
                },
            }
    except Exception:
        logger.exception("tiff_meta: 读取 %s 元数据失败", src_path)
        return None


def _safe_file_size(src_path: str) -> int:
    try:
        return Path(src_path).stat().st_size
    except OSError:
        return 0
