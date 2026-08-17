from osgeo import gdal, ogr, osr
import numpy as np
import sys
import os

from apps.foundation.geo.spectral import get_spectral_bands

def get_time():
    from datetime import datetime
    now = datetime.now()
    print(now.strftime("%Y-%m-%d %H:%M:%S"))

def get_in(argv_1):
    in_ras = argv_1
    if os.path.exists(in_ras):
        return True, in_ras
    else:
        get_time()
        print("请正确输入文件路径")
        return False, None

def get_out(argv_1):
    out_1 = argv_1
    return out_1

def get_cv(argv_1):
    try:
        cv = float(argv_1)
        return cv
    except ValueError:
        get_time()
        print("请正确输入阈值（数值类型）")
        return None

def get_command(argv):
    flag_in = 0
    flag_out = 0
    flag_cv = 0

    all_command = ["-in", "-input", "-out", "-output", "-cv"]

    in_ras = None
    out_1 = None
    cv = None

    i = 1
    while i < len(argv):
        command = argv[i]
        if command in all_command:
            if command in ["-in", "-input"]:
                valid, in_ras = get_in(argv[i + 1])
                if valid:
                    flag_in = 1
                    i += 1
                else:
                    return False, None, None, None
            elif command in ["-out", "-output"]:
                out_1 = get_out(argv[i + 1])
                flag_out = 1
                i += 1
            elif command == "-cv":
                cv = get_cv(argv[i + 1])
                if cv is not None:
                    flag_cv = 1
                    i += 1
                else:
                    return False, None, None, None
            else:
                get_time()
                print("请正确输入指令")
        i += 1

    if flag_in == 1 and flag_out == 1:
        if flag_cv == 1:
            return True, in_ras, out_1, cv
        else:
            cv = -0.2
            return True, in_ras, out_1, cv
    else:
        if flag_in == 0:
            get_time()
            print("请输入图像")
        if flag_out == 0:
            get_time()
            print("请输入输出地址")
        return False, None, None, None

def read_tiff(mDataset):
    mX = mDataset.RasterXSize
    mY = mDataset.RasterYSize
    mImgDataType = mDataset.GetRasterBand(1).DataType
    mBands = mDataset.RasterCount
    geoInformation = mDataset.GetGeoTransform()
    gdalProjection = mDataset.GetProjection()
    return mX, mY, mImgDataType, mBands, geoInformation, gdalProjection

def readasdouble(mB, j, i, nXBK, nYBK):
    _datatype = mB.DataType
    if _datatype == gdal.GDT_Byte:
        band_src = mB.ReadAsArray(j, i, nXBK, nYBK).astype(np.uint8)
    elif _datatype == gdal.GDT_UInt16:
        band_src = mB.ReadAsArray(j, i, nXBK, nYBK).astype(np.uint16)
    elif _datatype == gdal.GDT_Int16:
        band_src = mB.ReadAsArray(j, i, nXBK, nYBK).astype(np.int16)
    elif _datatype == gdal.GDT_UInt32:
        band_src = mB.ReadAsArray(j, i, nXBK, nYBK).astype(np.uint32)
    elif _datatype == gdal.GDT_Int32:
        band_src = mB.ReadAsArray(j, i, nXBK, nYBK).astype(np.int32)
    elif _datatype == gdal.GDT_Float32:
        band_src = mB.ReadAsArray(j, i, nXBK, nYBK).astype(np.float32)
    elif _datatype == gdal.GDT_Float64:
        band_src = mB.ReadAsArray(j, i, nXBK, nYBK).astype(np.float64)
    else:
        print("不支持的数据类型")
        return None
    band = band_src.astype(np.float64)
    return band

def water_extraction(mDataset_path, resultset_path, cv):
    mDataset = gdal.Open(mDataset_path)
    if mDataset is None:
        get_time()
        print("未能正确加载数据")
        get_time()
        print("FAIL")
        msg = f"Failed to open dataset: {mDataset_path}"
        raise Exception(msg)

    mX, mY, mImgDataType, mBands, geoInformation, gdalProjection = read_tiff(mDataset)

    bands = get_spectral_bands(mDataset)
    mG = mDataset.GetRasterBand(bands["green"])
    mNIR = mDataset.GetRasterBand(bands["nir"])

    BlockSize = 256

    driver = gdal.GetDriverByName('GTiff')
    try:
        os.remove(resultset_path)
    except:
        pass
    resultset = driver.Create(resultset_path, mX, mY, 1, gdal.GDT_Int16)
    if resultset is None:
        print("创建输出数据集失败")
        return

    for i in range(0, mY, BlockSize):
        for j in range(0, mX, BlockSize):
            nXBK = BlockSize
            nYBK = BlockSize

            if i + BlockSize > mY:
                nYBK = mY - i
            if j + BlockSize > mX:
                nXBK = mX - j

            green = readasdouble(mG, j, i, nXBK, nYBK)
            nearinfrared = readasdouble(mNIR, j, i, nXBK, nYBK)

            result = np.zeros((nYBK, nXBK), dtype=np.int16)

            mask = (green > 0) & (nearinfrared > 0) & (nearinfrared < 4000)
            temp = (green - nearinfrared) / (green + nearinfrared)
            result[mask & (temp > cv)] = 255

            resultset.GetRasterBand(1).WriteArray(result, j, i)

    resultset.SetGeoTransform(geoInformation)
    resultset.SetProjection(gdalProjection)

    mDataset = None
    resultset = None


def Ndwi_Run(in_ras, result_dir):
    # in_ras = fr"E:\xaunfuwu\OLD_DATA\jiashan_PMS_8m.tif"

    water_dir = os.path.join(result_dir,"NDWI")
    os.makedirs(water_dir,exist_ok=True)
    out_extraction = os.path.join(water_dir, "temp.tif") ### NDWI.tif结果
    out_extraction_shp = os.path.join(water_dir, "water_out.shp") ### 水体结果shp
    cv = 0

    # valid, in_ras, out_extraction_shp, cv = get_command(sys.argv)
    valid =True
    if not valid:
        get_time()
        print("输入有错误")
        return -1

    gdal.AllRegister()
    gdal.SetConfigOption("GDAL_FILENAME_IS_UTF8", "YES")
    gdal.SetConfigOption("SHAPE_ENCODING", "")
    # gdal.SetConfigOption("GDAL_DATA", "C:\\GDAL\\data")

    mDataset = gdal.Open(in_ras)
    if mDataset is None:
        get_time()
        print("未能正确加载数据")
        get_time()
        print("FAIL")
        gdal.GDALDestroyDriverManager()
        return -1

    get_time()
    print("正在计算NDWI")
    water_extraction(in_ras, out_extraction, cv)

    get_time()
    print("正在输出矢量")
    resultset = gdal.Open(out_extraction)
    filterband = resultset.GetRasterBand(1)
    filterband.SetNoDataValue(0)
    maskband = filterband.GetMaskBand()

    driver = ogr.GetDriverByName('ESRI Shapefile')
    try:
        os.remove(out_extraction_shp)
    except:
        pass
    water_vec = driver.CreateDataSource(out_extraction_shp)
    poSpatialRef = osr.SpatialReference()
    poSpatialRef.ImportFromWkt(resultset.GetProjection())
    polayer = water_vec.CreateLayer("DstLayer", poSpatialRef, ogr.wkbPolygon)
    oField = ogr.FieldDefn("value", ogr.OFTInteger)
    polayer.CreateField(oField)

    gdal.Polygonize(filterband, maskband, polayer, 0, [], None)

    mDataset = None
    resultset = None
    water_vec = None
    del driver
    # driver.Delete("temp.tif")
    gdal.GDALDestroyDriverManager()

    get_time()
    # print("SUCCESS")

    return out_extraction, out_extraction_shp