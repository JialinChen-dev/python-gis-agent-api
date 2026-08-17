from osgeo import gdal, osr, ogr
import numpy as np
from .loadshape import get_srcpolygon


def accuracy_verification(inputimg, zszpath,ayxspath,input2_path, outtif, widthdata=3):
    raster = gdal.Open(inputimg)
    ####将元数据进行裁剪处理 #行数
    boduancount = raster.RasterCount
    nXSize = raster.RasterXSize  # 列数
    nYSize = raster.RasterYSize
    geotransform = raster.GetGeoTransform()
    print(boduancount)
    bandRed = raster.GetRasterBand(3)
    bandNir = raster.GetRasterBand(4)
    print(bandNir)
    projection = raster.GetProjectionRef()
    pix_arrayRed = bandRed.ReadAsArray()
    pix_arrayRed = np.asarray(pix_arrayRed)
    pix_arrayNir = bandNir.ReadAsArray()
    pix_arrayNir = np.asarray(pix_arrayNir)
    print("栅格计算")
    # Cchla = -2913.8(B1 - B2) + 58.962
    ######叶绿素方法计算修改
    #########Cchla = -2913.8(B1-B2) + 58.9623
    ####增加考虑近红外光谱对于识别造成的影响
    ####增加考虑近红外光谱对于识别造成的影响，增加NDWI归一化公式
    if boduancount > 3:
        print("发现红外波段进行归一化处理")
        # pix_array_1 = (pix_arrayNRed - pix_arrayRed) / (pix_arrayNRed + pix_arrayRed)
        # pix_array_2 = (pix_arrayNRed - pix_arrayNir) / (pix_arrayNRed + pix_arrayNir)
        # pix_array_1 = np.where(pix_array_1 < 0.01, np.nan, pix_array_1)
        # pix_array_2 = np.where(pix_array_1 < 0.01, np.nan, pix_array_2)
        # tepix_array = -2069.2* (pix_arrayRed - pix_arrayNir) + 60.93
        # tepix_array = -2069.2 * (pix_arrayRed - pix_arrayNir) + 60.93
        tepix_array = -2069.2 * (pix_arrayRed - pix_arrayNir) + 60.93
        ### 对异常值判断
        pix_array = np.where(tepix_array < 0.5, 0.5, tepix_array)
        ###水体
        ds2 = gdal.Open(input2_path, gdal.GA_ReadOnly)
        if ds2 is None:
            raise Exception(f"无法打开文件: {input2_path}")
        band2 = ds2.GetRasterBand(1)
        arr2 = band2.ReadAsArray()
        tepix_array = pix_array * arr2
        del ds2

        # pix_array = np.where(pix_array < 0, np.nan, pix_array)
        # #### 生成水体区域数值
        # pix_array = np.where(pix_array > 1000, 150, pix_array)
    else:
        print("无需处理")
        tepix_array = -2069.2* (pix_arrayRed - pix_arrayNir) + 60.93
    tepix_array =  np.where(tepix_array > 150, 200, tepix_array)
    print("结束")
    del raster
    driver = gdal.GetDriverByName('GTiff')
    # if os.path.exists(newRasterfn):
    #     os.remove(newRasterfn)
    outRaster = driver.Create(outtif, nXSize, nYSize, 1, gdal.GDT_Float32)
    # 写入地理转换参数
    outRaster.SetGeoTransform(geotransform)
    outRaster.GetRasterBand(1).WriteArray(tepix_array)
    # 写入投影信息
    outRaster.SetProjection(projection)
    del outRaster
    print("进行真实值区域划分")
    zsztif = outtif.replace(".tif", "_zsz.tif")
    color_tuple = (50, 0, 0)
    get_srcpolygon(outtif, zszpath, zsztif, color_tuple=color_tuple, width= widthdata)
    print("案源线索探查结果展示")
    color_tuple_ayxs = (230, 0, 0)
    ayxs = outtif.replace(".tif", "_ayxs.tif")
    get_srcpolygon(outtif, ayxspath, ayxs, color_tuple=color_tuple_ayxs, width= widthdata*2)
    return [outtif, zsztif, ayxs]
# taskchi(fr"D:\360Downloads\专家验证-水生态破坏\精度验证\02-neimenggu-wuliangsuhai20231018\乌梁素海裁切数据.tif",
#         fr"D:\360Downloads\专家验证-水生态破坏\精度验证\02-neimenggu-wuliangsuhai20231018\内蒙古乌梁素海水华真实值\neimenggu_huangzao_truth.shp",
#         fr"D:\360Downloads\专家验证-水生态破坏\精度验证\02-neimenggu-wuliangsuhai20231018\内蒙古乌梁素海-10处案源线索区域\ayxs_32649.shp",
#         FR"D:\360Downloads\专家验证-水生态破坏\精度验证\02-neimenggu-wuliangsuhai20231018\waterbody.tif", "wlsh3.tif")


# taskchi(fr"D:\360Downloads\专家验证-水生态破坏\精度验证\05-河北唐山南湖\Tangshan_nanhu-gf1-wfv-20250602.tif",
#         FR"D:\360Downloads\专家验证-水生态破坏\精度验证\05-河北唐山南湖\nanhu_waterbody_tif.tif", "hbtsh.tif")


# taskchi(fr"D:\360Downloads\专家验证-水生态破坏\精度验证\04-吉林松花湖\atmcor_20241016_tif\atmcor_20241016_tif.tif",
#          fr"D:\360Downloads\专家验证-水生态破坏\精度验证\04-吉林松花湖\waterbody.tif", "jlshh.tif")


# taskchi(fr"D:\360Downloads\专家验证-水生态破坏\精度验证\01-huzhou-taihu20231030\20231030sentineltaihu.tif",
#         fr"D:\360Downloads\专家验证-水生态破坏\精度验证\01-huzhou-taihu20231030\de_easttaihu2.tif",'hzth.tif')


# taskchi(fr"D:\360Downloads\专家验证-水生态破坏\精度验证\03-taihu20240823\20240823gf1-wfv.tif",
#         fr"D:\360Downloads\专家验证-水生态破坏\精度验证\03-taihu20240823\de_easttaihu.tif",'th0823.tif')
