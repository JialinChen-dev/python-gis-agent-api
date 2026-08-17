import os
import sys
from osgeo import gdal, ogr, osr
import numpy as np

from apps.foundation.geo.spectral import get_spectral_bands

def get_time():
    import time
    current_time = time.localtime()
    print(time.strftime("%Y-%m-%d %H:%M:%S", current_time))


def read_tiff(dataset):
    m_x = dataset.RasterXSize
    m_y = dataset.RasterYSize
    m_img_data_type = dataset.GetRasterBand(1).DataType
    m_bands = dataset.RasterCount
    geo_information = dataset.GetGeoTransform()
    gdal_projection = dataset.GetProjection()
    return m_x, m_y, m_img_data_type, m_bands, geo_information, gdal_projection


def readasdouble(band, j, i, n_x_bk, n_y_bk):
    data_type = band.DataType
    band_src = band.ReadAsArray(j, i, n_x_bk, n_y_bk)
    result = band_src.astype(float)
    result[result < 0.000001] = 1
    return result


def calc_BOI(m_dataset, water_raspath, m_result, m_result_2, m_x, m_y):
    bands = get_spectral_bands(m_dataset)
    m_b = m_dataset.GetRasterBand(bands["blue"])
    m_g = m_dataset.GetRasterBand(bands["green"])
    m_r = m_dataset.GetRasterBand(bands["red"])
    water_ras = gdal.Open(water_raspath, gdal.GA_ReadOnly)
    m_w = water_ras.GetRasterBand(1)

    block_size = 256
    blue = None
    green = None
    red = None
    water = None
    result = None
    result_2 = None
    try:
        blue = readasdouble(m_b, 0, 0, m_x, m_y)
        green = readasdouble(m_g, 0, 0, m_x, m_y)
        red = readasdouble(m_r, 0, 0, m_x, m_y)
        water = m_w.ReadAsArray(0, 0, m_x, m_y).astype(int)

        result = blue.copy() * 0
        result_2 = blue.copy() * 0

        count = 0
        average_1 = 0
        average_2 = 0

        for i in range(0, m_y):
            for j in range(0, m_x):
                if water[i, j]>0:
                    # BOI 黑臭水体指数 = (G - R) / (B + G + R)（公开文献指数结构）
                    # 判定方式为工程化统计阈值（均值±2σ 异常检测），非论文原始判定
                    result[i, j] = (green[i, j] - red[i, j]) / (blue[i, j] + green[i, j] + red[i, j])
                    result[i, j] += 1
                    average_1 += result[i, j]
                    average_2 += result[i, j] ** 2
                    count += 1
                else:
                    result[i, j] = 0

        average_1 /= count
        average_2 /= count
        equa = np.sqrt(average_2 - average_1 ** 2)
        bar_1 = average_1 - 2 * equa
        bar_2 = average_1 + 2 * equa

        for i in range(0, m_y):
            for j in range(0, m_x):
                if water[i, j] > 0:
                    if result[i, j] < bar_1:
                        result_2[i, j] = 1
                    else:
                        result_2[i, j] = 0
                else:
                    result_2[i, j] = 0

        m_result.GetRasterBand(1).WriteArray(result)
        m_result_2.GetRasterBand(1).WriteArray(result_2)
    finally:
        del blue
        del green
        del red
        del water
        del result
        del result_2


def get_in(argv_1, argv_2):
    in_ras = argv_1
    in_vec = argv_2
    if os.path.exists(in_ras) and os.path.exists(in_vec):
        return in_ras, in_vec
    else:
        get_time()
        print("请正确输入文件路径")
        sys.exit(-1)


def get_out(argv_1, argv_2):
    return argv_1, argv_2


def get_command(argc, argv):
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
        sys.exit(-1)


def BOI_Run(result_dir, in_ras, water_out_shp):
    result_dir = result_dir
    tsm_dir = os.path.join(result_dir, "BOI")
    os.makedirs(tsm_dir, exist_ok=True)
    os.makedirs(result_dir, exist_ok=True)
    in_ras = in_ras
    in_vec = water_out_shp
    out_1 = os.path.join(tsm_dir, os.path.basename(in_ras).replace(".tif", "_BOI.tif"))
    out_2 = os.path.join(tsm_dir, os.path.basename(in_ras).replace(".tif", "_BOI_abnormal.shp"))
    gdal.AllRegister()
    gdal.SetConfigOption("GDAL_FILENAME_IS_UTF8", "YES")
    gdal.SetConfigOption("SHAPE_ENCODING", "")

    m_dataset = gdal.Open(in_ras, gdal.GA_ReadOnly)
    m_x, m_y, m_img_data_type, m_bands, geo_information, gdal_projection = read_tiff(m_dataset)

    result_driver = gdal.GetDriverByName("GTiff")
    water_vec = ogr.Open(in_vec)
    water_raspath = os.path.join(tsm_dir, "temp_1.tif")
    try:
        os.remove(water_raspath)
    except:
        pass
    water_ras = result_driver.Create(water_raspath, m_x, m_y, 1, gdal.GDT_Int16)
    water_ras.SetProjection(gdal_projection)
    water_ras.SetGeoTransform(geo_information)
    gdal.RasterizeLayer(water_ras, [1], water_vec.GetLayer(), None, None, burn_values=[1])
    water_ras = None
    del water_ras
    result_driver2 = gdal.GetDriverByName("GTiff")
    try:
        os.remove(out_1)
    except:
        pass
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
        sys.exit(-1)
    calc_BOI(m_dataset, water_raspath, m_result, m_result_2, m_x, m_y)
    filterband = m_result_2.GetRasterBand(1)
    filterband.SetNoDataValue(0)
    maskband = filterband.GetMaskBand()
    callback = gdal.TermProgress_nocb
    gdal.SieveFilter(m_result_2.GetRasterBand(1), maskband, m_result_2.GetRasterBand(1), 500, 4, callback=callback)
    gdal.Polygonize(filterband, maskband, layer, 0, [], None, None)

    m_dataset = None
    m_result = None
    m_result_2 = None
    water_vec = None
    water_ras = None
    m_result2band = None
    del m_result_2
    del m_result

    get_time()
    return out_1, out_2
if __name__ == "__main__":
    pass
