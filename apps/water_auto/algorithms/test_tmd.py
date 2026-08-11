from osgeo import gdal,osr,ogr
import numpy as np
import math


def testtmd(inputimg, input2_path, newRasterfn, red_band=1, nir_band=3):
    raster = gdal.Open(inputimg)
    ####将元数据进行裁剪处理 #行数
    boduancount = raster.RasterCount
    nXSize = raster.RasterXSize  # 列数
    nYSize = raster.RasterYSize
    geotransform = raster.GetGeoTransform()
    print(boduancount)
    if boduancount>3:
        bandRed = raster.GetRasterBand(red_band)
        bandNRed = raster.GetRasterBand(4)
        pix_arrayNRed = bandNRed.ReadAsArray()
        pix_arrayNRed = np.asarray(pix_arrayNRed)
    else:
        bandRed = raster.GetRasterBand(red_band)
    bandNir = raster.GetRasterBand(nir_band)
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
        tmd_begin = 3610.3 * (pix_arrayRed-pix_arrayNir) + 41.562
        ### 对异常值判断
        pix_array = np.where(tmd_begin >5 , 257.7 / np.sqrt(tmd_begin), 257.7 / np.sqrt(5.0))
        ###水体
        ds2 = gdal.Open(input2_path, gdal.GA_ReadOnly)
        if ds2 is None:
            raise Exception(
                f"无法打开水体掩膜文件: {input2_path}。"
                "请确认 spatial 库已导入水体掩膜参照（manage.py insert_pg_data geojson --model-type 水体掩膜 --province ... --name ...）"
            )
        band2 = ds2.GetRasterBand(1)
        arr2 = band2.ReadAsArray()
        tepix_array2 = pix_array * arr2
        del ds2

        # pix_array = np.where(pix_array < 0, np.nan, pix_array)
        # #### 生成水体区域数值
        # pix_array = np.where(pix_array > 1000, 150, pix_array)
    else:
        print("无需处理")
        tepix_array2 = -2069.2* (pix_arrayRed - pix_arrayNir) + 60.93

    print("结束")
    del raster
    driver = gdal.GetDriverByName('GTiff')
    outRaster = driver.Create(newRasterfn, nXSize, nYSize, 1, gdal.GDT_Float32)
    outRaster.SetGeoTransform(geotransform)
    outRaster.GetRasterBand(1).WriteArray(tepix_array2)
    # 写入投影信息
    outRaster.SetProjection(projection)

    del outRaster


# maketif(fr"E:\空天院区\专家验证-水生态破坏\大范围\五参数\atmcor-20250511.tif", "E:\空天院区\专家验证-水生态破坏\大范围\五参数\waterbody.tif")