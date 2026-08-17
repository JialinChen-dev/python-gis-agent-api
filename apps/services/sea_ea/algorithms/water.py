import numpy as np
from matplotlib import pyplot as plt
from osgeo import gdal, gdal_array  # 导入读取遥感影像的库
import cv2
from numba import jit
from PIL import Image
import matplotlib.pyplot as plt
import os

from apps.foundation.geo.spectral import get_spectral_bands


def visual(ndwi):
    fig = plt.figure(figsize=(20, 6))
    for i in range(5):
        ndwi_ = ndwi.copy()
        threshold = (i + 1) * 0.05
        plt.subplot(1, 5, i + 1), plt.title('threshold=  %.3f' % threshold), plt.axis('off')
        ndwi_[ndwi_ > threshold] = 255
        ndwi_[ndwi_ <= threshold] = 0
        # plt.imshow(Image.fromarray(np.uint8(ndwi_)))
    # plt.show()
    # fig = plt.figure(figsize=(20, 6))
    # for i in range(5):
    #     ndwi_ = ndwi.copy()
    #     threshold = (i + 1) * 2.5
    #     plt.subplot(1, 5, i + 1), plt.title('threshold=  %.3f' % threshold), plt.axis('off')
    #     ndwi_[ndwi_ > threshold] = 255
    #     ndwi_[ndwi_ <= threshold] = 0
    #     plt.imshow(Image.fromarray(np.uint8(ndwi_)))
    # plt.show()

##计算水体指数NDWI,
def water_extract_NDWI(fileName,NDWI_path):
    in_ds = gdal.Open(fileName)  # 打开样本文件
    # 读取tif影像信息
    xsize = in_ds.RasterXSize  # 获取行列数
    ysize = in_ds.RasterYSize
    bands = in_ds.RasterCount  # 获取波段数
    geotransform = in_ds.GetGeoTransform() # 获取仿射矩阵信息
    projection = in_ds.GetProjectionRef()   # 获取投影信息
    block_data = in_ds.ReadAsArray(0,0,xsize,ysize).astype(np.float32) # 获取影像信息
    # block_data = in_ds.ReadAsArray()
    # band1 = in_ds.GetRasterBand(1)
    # datatype = band1.DataType
    print("波段数为：", bands)
    print("行数为：", xsize)
    print("列数为：", ysize)
    print("projection为：", projection)
    print("geotransform为：", geotransform)

    # 按传感器自动获取绿/近红外波段（S2: B3/B8, Landsat8: B3/B5, GF: B2/B4）
    bands = get_spectral_bands(in_ds)
    G = block_data[bands["green"] - 1, :, :]
    NIR = block_data[bands["nir"] - 1, :, :]

    np.seterr(divide='ignore', invalid='ignore')    #忽略除法中的NaN值

    # 计算归一化差异水体指数NDWI（McFeeters 1996）
    NDWI = (G - NIR) * 1.0 / (G + NIR)

    #判定不同阈值下水体识别的效果图
    visual(NDWI)

    # # 生成tif遥感影像,将水体指数tif图保存
    writetif(1, xsize, ysize, projection, geotransform, NDWI,NDWI_path)
    print("NDWI图像生成成功！")
    del in_ds
    return NDWI, xsize, ysize, projection, geotransform

##指定阈值下,根据阈值划分水体和分水体,生成掩膜二值图
def NDWI_threshold(NDWI,threshold,xsize, ysize, projection, geotransform,mask_tif,mask_jpg):
    # 根据阈值划分水体与分水体
    NDWI = go_fast_NDWI(NDWI, threshold)     #使用numba加快for循环运行速度

    # 最后对图像进行开运算进行去噪，即先腐蚀后膨胀
    kernel = np.ones((5, 5), np.uint16)
    # kernel = np.ones((5, 5), np.uint8)
    opening = cv2.morphologyEx(NDWI, cv2.MORPH_OPEN, kernel)

    # 生成掩膜二值图——采用gdal保，包含地理信息等
    writetif(1, xsize, ysize, projection, geotransform, opening,
             mask_tif)
    print("NDWI二值化掩膜图像生成成功！")

    # # # 生成掩膜二值图——采用opencv简单划分
    retval, NDWI_mask = cv2.threshold(NDWI, threshold, 255, cv2.THRESH_BINARY)
    cv2.imwrite(mask_jpg, NDWI_mask)


def writetif(im_bands, xsize, ysize, projection, geotransform, img, outimgname):
    driver = gdal.GetDriverByName('GTiff')
    dataset = driver.Create(outimgname, xsize, ysize, im_bands, gdal.GDT_Float32)  # 1为波段数量
    dataset.SetProjection(projection)  # 写入投影
    dataset.SetGeoTransform(geotransform)  # 写入仿射变换参数
    if im_bands == 1:
        dataset.GetRasterBand(1).WriteArray(img)  # 写入数组数据
    else:
        for i in range(im_bands):
            dataset.GetRasterBand(i + 1).WriteArray(img[i])
    del dataset

@jit(nopython=True)
def go_fast_NDWI(NDWI, threshold):
    for row in range(NDWI.shape[0]):
        for col in range(NDWI.shape[1]):
            if NDWI[row, col] >= threshold:
                NDWI[row, col] = 1
            else:
                NDWI[row, col] = 0
    return NDWI

def read_tiff(mDataset):
    mX = mDataset.RasterXSize
    mY = mDataset.RasterYSize
    mImgDataType = mDataset.GetRasterBand(1).DataType
    mBands = mDataset.RasterCount
    geoInformation = mDataset.GetGeoTransform()
    gdalProjection = mDataset.GetProjection()
    return mX, mY, mImgDataType, mBands, geoInformation, gdalProjection


def readasdouble(band, maskset,j, i, n_x_bk, n_y_bk,maskX, maskY):
    """读取图像数据并转换为double类型，处理类似原C++代码中的逻辑，根据不同数据类型转换"""
    if n_x_bk > maskX:
        comparex = maskX
    else:
        comparex = n_x_bk
    if n_y_bk > maskY:
        comparey = maskY
    else:
        comparey = n_y_bk
    ####第一波段结果 红色波段结果
    band_src = band.GetRasterBand(1).ReadAsArray(j, i, comparex, comparey)
    result = band_src.astype(float)
    ####第二波段结果 绿色波段结果
    band2_src = band.GetRasterBand(2).ReadAsArray(j, i, comparex, comparey)
    result2 = band2_src.astype(float)
    ### 第三波段结果
    band3_src = band.GetRasterBand(3).ReadAsArray(j, i, comparex, comparey)
    result3 = band3_src.astype(float)
    ###淹模
    band_mask = maskset.ReadAsArray(j, i, comparex, comparey)
    maskresult = band_mask.astype(float)
    ### 根据淹模数值判断剔除掉非水体的部分
    result = np.where(maskresult<0.02,0,result)
    result2 = np.where(maskresult<0.02,0,result2)
    result3 = np.where(maskresult<0.02,0,result3)
    return result,result2,result3,comparex,comparey
    # del
    # return result

####结果剔除非水体部分的值
def delete_mask(outtif, masktif):
    outset = gdal.Open(outtif)
    maskset = gdal.Open(masktif)
    ### 结果波段
    mX, mY, mImgDataType, mBands, outgeoInformation, outgdalProjection = read_tiff(outset)
    ### 掩膜信息
    maskX, maskY, mImgDataType, maskBands, geoInformation, gdalProjection = read_tiff(maskset)
    ###剔除非水体的部分
    result, result2, result3, comparex, comparey = readasdouble(outset, maskset.GetRasterBand(1), 0, 0, mX, mY, maskX, maskY)
    del outset
    del maskset
    result_driver3 = gdal.GetDriverByName("GTiff")
    m_result_2 = result_driver3.Create(outtif, comparex, comparey, 3, gdal.GDT_UInt16)
    m_result_2.SetProjection(outgdalProjection)
    m_result_2.SetGeoTransform(outgeoInformation)
    m_result_2.GetRasterBand(1).WriteArray(result)
    m_result_2.GetRasterBand(2).WriteArray(result2)
    m_result_2.GetRasterBand(3).WriteArray(result3)
    result_driver3 = None
    m_result_2 = None
    del result_driver3
    del m_result_2


#### 提取水体淹模
def getmasktif(inputtif,mask_tif):
    main_dir = os.path.join(os.path.dirname(__file__), "water")
    os.makedirs(main_dir, exist_ok=True)
    NDWI_path = os.path.join(main_dir, "NDWI0.tif")
    # inputtif =inputtif
    # inputtif = fr'D:\围海养殖案源靶区\洋浦经济开发区\ENVI_Gram_Classic_Task_1.tif'
    NDWI, xsize, ysize, projection, geotransform = \
        water_extract_NDWI(inputtif, NDWI_path)
    threshold = 0.02
    # threshold = 0.000001
    # 生成掩膜二值图——采用gdal保，包含地理信息等
    # mask_tif = mask_tif
    mask_jpg = os.path.join(main_dir, "NDWI_mask0.01.jpg")
    # # # 生成掩膜二值图——采用opencv简单划分
    NDWI_threshold(NDWI, threshold, xsize, ysize, projection, geotransform, mask_tif, mask_jpg)


if __name__ == '__main__':
    pass
    # # 读取原始影像进行水体提取GF02_PA1_049909_20231102_KS6K1_01_056_L1A_01
    # if __name__ == '__main__':
    # inputtif = fr"C:\Users\Admin\Desktop\fsdownload\VGT_NDVI_TIME_warp.tif"
    # mask_tif = inputtif.replace(".tif", "mask.tif")
    # getmasktif(inputtif, mask_tif)
    # outtif = fr"C:\Users\Admin\Desktop\fsdownload\VGT_NDVI_TIME.tif"
    # masktif = mask_tif
    # delete_mask(outtif, masktif)