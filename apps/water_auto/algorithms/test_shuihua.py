from osgeo import gdal,osr,ogr
import numpy as np
import math
from .loadshape import get_srcpolygon


def Warp(intput_file, shp_path, out_file):
    input_raster = gdal.Open(intput_file)
    # 利用gdal.Warp进行裁剪
    result = gdal.Warp(
        out_file,
        input_raster,
        format='GTiff',
        cutlineDSName=shp_path,  # 用于裁剪的矢量
        cropToCutline=True,  # 是否使用cutlineDSName的extent作为输出的界线
        dstNodata=0  # 输出数据的nodata值
    )
    del result


def test_shuihua(newRasterfn,zsshp):
    ###
    print("获取水华的掩膜区域")
    # Warp(inputimg, inputshp, newRasterfn)
    print("获取水华的真实值")
    outtif = newRasterfn.replace(".tif", "_zsz.tif")
    color_tuple = (20, 0,0)
    get_srcpolygon(newRasterfn, zsshp, outtif, color_tuple=color_tuple)
    return outtif
# maketif(fr"E:\空天院区\专家验证-水生态破坏\大范围\五参数\atmcor-20250511.tif", "E:\空天院区\专家验证-水生态破坏\大范围\五参数\waterbody.tif")