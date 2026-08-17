"""多光谱传感器光谱波段号映射（1-based）。

波段号按传感器官方波段定义：
- Sentinel-2（ESA）：B2=Blue(490nm), B3=Green(560nm), B4=Red(665nm),
  B8=NIR(842nm), B11=SWIR1(1610nm)
- Landsat 8/9（USGS）：B2=Blue(482nm), B3=Green(561nm), B4=Red(655nm),
  B5=NIR(865nm), B6=SWIR1(1610nm)
- GF-1/GF-2 PMS（官方）：B1=Blue, B2=Green, B3=Red, B4=NIR（无 SWIR）
- GF 三波段：B1=Blue, B2=Green, B3=Red（无 NIR/SWIR）
"""


def get_spectral_bands(ds_or_count):
    """返回 {blue, green, red, nir, swir} 的 1-based 波段号字典。

    支持 gdal 数据集对象或波段数整数；无对应波段时为 None。
    不支持的波段数显式报错，避免静默使用错误波段导致结果失真。
    """
    n = (
        ds_or_count.RasterCount
        if hasattr(ds_or_count, "RasterCount")
        else int(ds_or_count)
    )
    if n >= 12:
        return {"blue": 2, "green": 3, "red": 4, "nir": 8, "swir": 11}
    if n == 11:
        return {"blue": 2, "green": 3, "red": 4, "nir": 5, "swir": 6}
    if n == 4:
        return {"blue": 1, "green": 2, "red": 3, "nir": 4, "swir": None}
    if n == 3:
        return {"blue": 1, "green": 2, "red": 3, "nir": None, "swir": None}
    raise ValueError(
        f"不支持的输入波段数 {n}：支持 Sentinel-2(>=12 波段)、Landsat 8/9(11 波段)、"
        f"GF-1/GF-2(4 波段)、GF 三波段(3)。请检查输入影像是否为多光谱数据。"
    )
