import os
import sys
from osgeo import gdal, ogr, osr
import numpy as np

from apps.foundation.geo.spectral import get_spectral_bands

def get_time():
    """获取当前时间并按照一定格式输出（这里简单使用Python的内置时间模块示例，原C++代码中用的是CTime相关类）"""
    import time
    current_time = time.localtime()
    print(time.strftime("%Y-%m-%d %H:%M:%S", current_time))


def read_tiff(dataset):
    """读取遥感影像的相关信息，如大小、波段数、地理信息、投影信息等"""
    m_x = dataset.RasterXSize
    m_y = dataset.RasterYSize
    m_img_data_type = dataset.GetRasterBand(1).DataType
    m_bands = dataset.RasterCount
    geo_information = dataset.GetGeoTransform()
    gdal_projection = dataset.GetProjection()
    return m_x, m_y, m_img_data_type, m_bands, geo_information, gdal_projection


def readasdouble(band, j, i, n_x_bk, n_y_bk):
    """读取图像数据并转换为double类型"""
    band_src = band.ReadAsArray(j, i, n_x_bk, n_y_bk)
    return band_src.astype(float)


def calc_TSM(m_dataset, water_raspath, m_result, m_result_2, m_x, m_y):
    """进行主要的TSM相关计算以及后续的异常值判断等操作"""
    bands = get_spectral_bands(m_dataset)
    if bands["nir"] is None:
        raise ValueError("TSM 计算需要近红外波段，请使用含 NIR 波段的影像")
    m_b = m_dataset.GetRasterBand(bands["blue"])
    m_g = m_dataset.GetRasterBand(bands["green"])
    m_r = m_dataset.GetRasterBand(bands["red"])
    m_nir = m_dataset.GetRasterBand(bands["nir"])
    water_ras = gdal.Open(water_raspath, gdal.GA_ReadOnly)
    m_w = water_ras.GetRasterBand(1)

    block_size = 256
    blue = None
    green = None
    red = None
    nearinfrared = None
    water = None
    result = None
    result_2 = None
    try:
        blue = readasdouble(m_b, 0, 0, m_x, m_y)
        green = readasdouble(m_g, 0, 0, m_x, m_y)
        red = readasdouble(m_r, 0, 0, m_x, m_y)
        nearinfrared = readasdouble(m_nir, 0, 0, m_x, m_y)
        water = m_w.ReadAsArray(0, 0, m_x, m_y).astype(int)

        result = np.zeros_like(blue)
        result_2 = np.zeros_like(blue)

        water_mask = water > 0
        count = int(water_mask.sum())

        # 向量化：替代原全像素双重循环（大影像 10^7 像素时 Python 循环达分钟级）
        result = np.where(
            water_mask,
            (5562 * np.abs(red - 0.75 * green + 0.25 * nearinfrared) + 4.37) / 10000,
            0.0,
        )
        sel = result[water_mask]
        average_1 = float(sel.sum())
        average_2 = float((sel ** 2).sum())

        if count == 0:
            m_result.GetRasterBand(1).WriteArray(result)
            m_result_2.GetRasterBand(1).WriteArray(result_2)
            return

        average_1 /= count
        average_2 /= count
        # clip 防御浮点误差导致的极小负值开根 NaN（原 math.sqrt 会直接抛错）
        equa = np.sqrt(np.clip(average_2 - average_1 ** 2, 0.0, None))
        bar_1 = average_1 - 2 * equa
        bar_2 = average_1 + 2 * equa

        # 向量化：替代原全像素二次循环
        result_2 = np.where(water_mask & (result > bar_2), 1.0, 0.0)
                # for y in range(n_y_bk):
                #     for x in range(n_x_bk):
                        # if sub_water[y, x] > 0:
                        #     if sub_result[y, x] > bar_2:
                        #         sub_result_2[y, x] = 1
                        #     else:
                        #         sub_result_2[y, x] = 0
                # for x in range(n_x_bk):
                #     for y in range(n_y_bk):

        m_result.GetRasterBand(1).WriteArray(result)
        m_result_2.GetRasterBand(1).WriteArray(result_2)
    finally:
        del blue
        del green
        del red
        del nearinfrared
        del water
        del result
        del result_2

def get_in(argv_1, argv_2):
    """获取输入文件路径并判断是否存在"""
    in_ras = argv_1
    in_vec = argv_2
    if os.path.exists(in_ras) and os.path.exists(in_vec):
        return in_ras, in_vec
    else:
        get_time()
        print("请正确输入文件路径")
        raise RuntimeError("文件路径不正确")

def get_out(argv_1, argv_2):
    """获取输出文件路径"""
    return argv_1, argv_2

def get_command(argc, argv):
    """解析命令行参数获取输入输出路径等信息"""
    flag_in = 0
    flag_out = 0
    in_ras = ""
    in_vec = ""
    out_1 = ""
    out_2 = ""
    all_command = ["-in", "-input", "-out", "-output"]
    i = 1
    while i < argc:
        command = argv[i]
        for j in range(len(all_command)):
            if command == all_command[j]:
                if j in [0, 1]:
                    in_ras, in_vec = get_in(argv[i + 1], argv[i + 2])
                    flag_in = 1
                    i += 2
                elif j in [2, 3]:
                    out_1, out_2 = get_out(argv[i + 1], argv[i + 2])
                    flag_out = 1
                    i += 2
                else:
                    get_time()
                    print("请正确输入指令")
        i += 1
    if flag_in == 1 and flag_out == 1:
        return in_ras, in_vec, out_1, out_2
    else:
        if flag_in == 0:
            get_time()
            print("请输入图像")
        if flag_out == 0:
            get_time()
            print("请输入输出地址")
        raise RuntimeError("输入参数不足")


def Tsm_Run(result_dir, in_ras, water_out_shp):
    result_dir = result_dir
    tsm_dir = os.path.join(result_dir, "TSM")
    os.makedirs(tsm_dir, exist_ok=True)
    os.makedirs(result_dir, exist_ok=True)
    # in_ras, in_vec, out_1, out_2 = get_command(argc, sys.argv)
    in_ras = in_ras
    in_vec = water_out_shp
    out_1 = os.path.join(tsm_dir, os.path.basename(in_ras).replace(".tif", "_TSM.tif"))
    out_2 = os.path.join(tsm_dir, os.path.basename(in_ras).replace(".tif", "_TSM_abnormal.shp"))
    gdal.AllRegister()
    gdal.SetConfigOption("GDAL_FILENAME_IS_UTF8", "YES")
    gdal.SetConfigOption("SHAPE_ENCODING", "")
    # gdal.SetConfigOption("GDAL_DATA", r"C:\GDAL\data")

    m_dataset = gdal.Open(in_ras, gdal.GA_ReadOnly)
    if m_dataset is None:
        with rasterio.open(in_ras) as src:
            m_x = src.width
            m_y = src.height
            m_img_data_type = gdal.GDT_Float32
            m_bands = src.count
            geo_information = list(src.transform)
            gdal_projection = src.crs.wkt
    else:
        m_x, m_y, m_img_data_type, m_bands, geo_information, gdal_projection = read_tiff(m_dataset)

    # 创建输出的栅格数据集
    result_driver = gdal.GetDriverByName("GTiff")
    water_vec = ogr.Open(in_vec)
    water_raspath = os.path.join(tsm_dir,"temp_1.tif")
    try:
        os.remove(water_raspath)
    except:
        pass
    water_ras = result_driver.Create(water_raspath, m_x, m_y, 1, gdal.GDT_Int16)
    water_ras.SetProjection(gdal_projection)
    water_ras.SetGeoTransform(geo_information)
    gdal.RasterizeLayer(water_ras, [1], water_vec.GetLayer(), None, None, burn_values=[1])
    ####
    water_ras = None
    del water_ras
    result_driver2 = gdal.GetDriverByName("GTiff")
    try:
        os.remove(out_1)
    except:
        pass
    # os.remove(out_1)
    m_result = result_driver2.Create(out_1, m_x, m_y, 1, gdal.GDT_Float64)
    m_result.SetProjection(gdal_projection)
    m_result.SetGeoTransform(geo_information)
    result_driver3 = gdal.GetDriverByName("GTiff")
    temp2 = os.path.join(tsm_dir,"temp_2.tif")
    try:
        os.remove(temp2)
    except:
        pass
    m_result_2 = result_driver3.Create(temp2, m_x, m_y, 1, gdal.GDT_Float64)
    m_result_2.SetProjection(gdal_projection)
    m_result_2.SetGeoTransform(geo_information)

    vector_driver = ogr.GetDriverByName("ESRI Shapefile")
    abnormal_vec = vector_driver.CreateDataSource(out_2)
    spatial_ref = osr.SpatialReference()
    spatial_ref.ImportFromWkt(gdal_projection)
    layer = abnormal_vec.CreateLayer("DstLayer", spatial_ref, ogr.wkbPolygon)
    field_def = ogr.FieldDefn("value", ogr.OFTInteger)
    layer.CreateField(field_def)

    if m_dataset is None:
        get_time()
        print("未能正确加载数据")
        get_time()
        print("FAIL")
        raise RuntimeError("未能正确加载数据")
    calc_TSM(m_dataset, water_raspath, m_result, m_result_2, m_x, m_y)
    # m_resultband = gdal.Open(out_1, gdal.GA_ReadOnly)
    # gdal.SieveFilter(m_result_2.GetRasterBand(1), None, m_result_2.GetRasterBand(1), 100, 8, None, None, None)
    # gdal.SieveFilter(m_result2band, None, m_result2band, 100, 8, None, None, None)
    filterband = m_result_2.GetRasterBand(1)
    filterband.SetNoDataValue(0)
    maskband = filterband.GetMaskBand()
    callback = gdal.TermProgress_nocb
    ## python 滤波过滤
    gdal.SieveFilter(m_result_2.GetRasterBand(1), maskband, m_result_2.GetRasterBand(1), 100, 8, callback=callback)
    gdal.Polygonize(filterband, maskband, layer, 0, [], None, None)

    m_dataset = None
    m_result = None
    m_result_2 = None
    water_vec = None
    water_ras = None
    m_result2band = None
    del m_result_2
    del m_result

    # result_driver.Delete("temp_1.tif")
    # result_driver.Delete("temp_2.tif")

    get_time()
    # print("SUCCESS")
    return out_1,out_2
if __name__ == "__main__":
    pass
    # argc = len(sys.argv)
    # if argc < 5:
    #     get_time()
    #     print("输入参数不足")
    #     sys.exit(-1)
    # in_ras = fr""
    # result_dir = fr"../OLD_DATA/result"
    # os.makedirs(result_dir, exist_ok=True)
    # # in_ras, in_vec, out_1, out_2 = get_command(argc, sys.argv)
    # in_ras = fr"E:\20241127\inputdata\jiashan_PMS_8m.tif"
    # in_vec = fr"test.shp"
    # out_1 = os.path.join(result_dir, os.path.basename(in_ras).replace(".tif","_TSM.tif"))
    # out_2 = os.path.join(result_dir, os.path.basename(in_ras).replace(".tif", "_TSM_abnormal.shp"))
    # gdal.AllRegister()
    # # 设置相关配置选项（原C++中对GDAL配置相关代码转换）
    # gdal.SetConfigOption("GDAL_FILENAME_IS_UTF8", "NO")
    # gdal.SetConfigOption("SHAPE_ENCODING", "")
    # # gdal.SetConfigOption("GDAL_DATA", r"C:\GDAL\data")
    #
    # m_dataset = gdal.Open(in_ras, gdal.GA_ReadOnly)
    # m_x, m_y, m_img_data_type, m_bands, geo_information, gdal_projection = read_tiff(m_dataset)
    #
    # # 创建输出的栅格数据集
    # result_driver = gdal.GetDriverByName("GTiff")
    # water_vec = ogr.Open(in_vec)
    # water_raspath = "temp_1.tif"
    # water_ras = result_driver.Create(water_raspath, m_x, m_y, 1, gdal.GDT_Int16)
    # water_ras.SetProjection(gdal_projection)
    # water_ras.SetGeoTransform(geo_information)
    # gdal.RasterizeLayer(water_ras, [1], water_vec.GetLayer(), None, None, burn_values=[1])
    # ####
    # water_ras = None
    # del water_ras
    # result_driver2 = gdal.GetDriverByName("GTiff")
    # os.remove(out_1)
    # m_result = result_driver2.Create(out_1, m_x, m_y, 1, gdal.GDT_Float64)
    # m_result.SetProjection(gdal_projection)
    # m_result.SetGeoTransform(geo_information)
    # result_driver3 = gdal.GetDriverByName("GTiff")
    # os.remove("temp_2.tif")
    # m_result_2 = result_driver3.Create("temp_2.tif", m_x, m_y, 1, gdal.GDT_Float64)
    # m_result_2.SetProjection(gdal_projection)
    # m_result_2.SetGeoTransform(geo_information)
    #
    # vector_driver = ogr.GetDriverByName("ESRI Shapefile")
    # abnormal_vec = vector_driver.CreateDataSource(out_2)
    # spatial_ref = osr.SpatialReference()
    # spatial_ref.ImportFromWkt(gdal_projection)
    # layer = abnormal_vec.CreateLayer("DstLayer", spatial_ref, ogr.wkbPolygon)
    # field_def = ogr.FieldDefn("value", ogr.OFTInteger)
    # layer.CreateField(field_def)
    #
    # if m_dataset is None:
    #     get_time()
    #     print("未能正确加载数据")
    #     get_time()
    #     print("FAIL")
    #     sys.exit(-1)
    # calc_TSM(m_dataset, water_raspath, m_result, m_result_2, m_x, m_y)
    # # m_resultband = gdal.Open(out_1, gdal.GA_ReadOnly)
    # # gdal.SieveFilter(m_result_2.GetRasterBand(1), None, m_result_2.GetRasterBand(1), 100, 8, None, None, None)
    # # gdal.SieveFilter(m_result2band, None, m_result2band, 100, 8, None, None, None)
    # filterband = m_result_2.GetRasterBand(1)
    # filterband.SetNoDataValue(0)
    # maskband = filterband.GetMaskBand()
    # callback = gdal.TermProgress_nocb
    # ## python 滤波过滤
    # gdal.SieveFilter(m_result_2.GetRasterBand(1), maskband, m_result_2.GetRasterBand(1), 100, 8, callback=callback)
    # gdal.Polygonize(filterband, maskband, layer, 0, [], None, None)
    #
    # m_dataset = None
    # m_result = None
    # m_result_2 = None
    # water_vec = None
    # water_ras = None
    # m_result2band = None
    # del m_result_2
    # del m_result
    #
    # # result_driver.Delete("temp_1.tif")
    # # result_driver.Delete("temp_2.tif")
    #
    # get_time()
    # print("SUCCESS")