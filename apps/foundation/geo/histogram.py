"""影像直方图统计（planner Agent 感知用，plan §9.4 calc_histogram 工具支撑）。

纯函数、无 Django 依赖（与 raster.py / tiff_meta.py 同风格）：rasterio 窗口化
降采样（out_shape）后按波段统计 min/max/mean/std + bins 直方图，供 planner 推断
浑浊度分布等影像驱动参数线索（水域破碎度高 → min_polygon 调小，均质 → 调大）。
大图安全：out_shape 降采样走分块读取/overview，不会整幅解码进内存，~1s 内完成。
"""
import logging

import numpy as np
import rasterio
from rasterio.enums import Resampling

logger = logging.getLogger(__name__)


def calc_histogram(src_path: str, max_side: int = 512, bins: int = 16,
                   max_bands: int = 6):
    """影像直方图统计；失败（无法打开/读取/全部无效）返回 None。

    返回结构：
      {"count": 波段数, "width": 原图宽, "height": 原图高,
       "bands": [{"index": 1-based 波段号, "min", "max", "mean", "std",
                  "histogram": [bins 计数], "edges": [bins+1 边界]}, ...]}
    至多统计前 max_bands 个波段（高光谱/大波段影像控制耗时）。
    """
    try:
        with rasterio.open(src_path) as src:
            x, y = src.width, src.height
            if not x or not y:
                return None
            scale = min(1.0, max_side / max(x, y))
            tw = max(1, round(x * scale))
            th = max(1, round(y * scale))
            bands = []
            for i in range(1, min(src.count, max_bands) + 1):
                arr = src.read(
                    i, out_shape=(th, tw), resampling=Resampling.average,
                )
                arr = arr.astype("float32")
                if src.nodata is not None:
                    arr = np.where(arr == src.nodata, np.nan, arr)
                valid = arr[np.isfinite(arr)]
                if valid.size == 0:
                    continue
                hist, edges = np.histogram(valid, bins=bins)
                bands.append({
                    "index": i,
                    "min": float(valid.min()),
                    "max": float(valid.max()),
                    "mean": float(valid.mean()),
                    "std": float(valid.std()),
                    "histogram": [int(v) for v in hist],
                    "edges": [float(v) for v in edges],
                })
            if not bands:
                return None
            return {
                "count": src.count,
                "width": x,
                "height": y,
                "bands": bands,
            }
    except Exception:  # noqa: BLE001 —— 失败返回 None，调用方降级
        logger.warning("histogram: 读取 %s 直方图失败", src_path, exc_info=True)
        return None
