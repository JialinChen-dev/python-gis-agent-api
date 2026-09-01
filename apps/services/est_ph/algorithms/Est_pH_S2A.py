import datetime
import os
import subprocess
from osgeo import gdal
import numpy as np
import shutil
import os
import time

from apps.foundation.geo.spectral import get_spectral_bands
from osgeo import gdal
from osgeo import osr
from osgeo import ogr
import json
import xml.dom.minidom
import sys
import tqdm
import math
from tqdm import tqdm, trange
from pyproj import CRS, Transformer
import rasterio
from PIL import Image, ImageDraw
import copy


# GDAL_DATA / PROJ_LIB should be configured via system env or Django settings,
# not overridden at runtime (causes concurrency issues in multi-worker mode).

# DB 连接仅遗留 __main__ CLI 使用；一律环境变量注入，无默认口令（fail-fast）

from PIL import Image
import os


def tif_to_png(input_path, output_path):
    try:
        from PIL import Image
        import numpy as np
        ds = gdal.Open(input_path)
        if ds is None:
            print(f"无法打开: {input_path}")
            return
        band = ds.GetRasterBand(1)
        data = band.ReadAsArray()
        ds = None
        data = np.nan_to_num(data, nan=0)
        if data.max() > data.min():
            data = (data - data.min()) / (data.max() - data.min()) * 255
        data = data.astype(np.uint8)
        Image.fromarray(data, mode="L").save(output_path, "PNG")
    except Exception as e:
        print(f"PNG转换失败: {e}")


import traceback
import time
import json
import pymysql
import datetime


def _legacy_db_connect():
    import os as _os
    import pymysql

    missing = [k for k in ("MYSQL_HOST", "MYSQL_USER", "MYSQL_PASSWORD", "MYSQL_NAME") if not _os.environ.get(k)]
    if missing:
        raise RuntimeError("遗留 DB 连接需要环境变量: " + ", ".join(missing))
    return pymysql.connect(
        host=_os.environ["MYSQL_HOST"],
        port=int(_os.environ.get("MYSQL_PORT", "3306")),
        user=_os.environ["MYSQL_USER"],
        password=_os.environ["MYSQL_PASSWORD"],
        database=_os.environ["MYSQL_NAME"],
        cursorclass=pymysql.cursors.DictCursor,
    )


def datatoRSdb(Begin_Time, End_Time, Use_Time, Work_Status, InputFileNames, Log_File_Name):
    dbConn = _legacy_db_connect()
    cursor = dbConn.cursor()
    InputFileNames = os.path.basename(InputFileNames)
    current_time = int(datetime.datetime.today().timestamp())
    INSERT_sql = f"""INSERT IGNORE INTO `work_flow_info_main`(`Work_flow_Name_EN`, `Work_flow_Name_CN`,`Work_flow_Template_ID`,`Satellite_Name`,
                    `Sensor_Name`,`Work_Pattern`,`Work_Status`,`Begin_Time`,`End_Time`,`Use_Time`,`InputFileNames`,`Log_File_Name`
                    ) VALUES (%s, %s, %s, %s,%s, %s,%s, %s, %s,%s,%s,%s)"""
    insert_list = [(f"{os.path.splitext(InputFileNames)[0]}_{current_time}", "土地盐碱化", 3403, "S2A", "MSI", 1, Work_Status, Begin_Time,
                    End_Time, Use_Time, InputFileNames, Log_File_Name)]
    res = cursor.executemany(INSERT_sql, insert_list)
    dbConn.commit()
    cursor.close()
    dbConn.close()


def Show_Progress(percent, msg, tag):
    print("开始进程......")
    if 25 <= percent * 100 <= 26:
        print("进度：" + "%.2f" % (percent * 100) + "%")
    if 50 <= percent * 100 <= 51:
        print("进度：" + "%.2f" % (percent * 100) + "%")
    if 75 <= percent * 100 <= 76:
        print("进度：" + "%.2f" % (percent * 100) + "%")


def Projection_Transform(path_input1, path_output1):
    ds_input = gdal.Open(path_input1, 1)
    ds = gdal.Warp(path_output1, ds_input, dstSRS="EPSG:4326", targetAlignedPixels=True)
    ds.BuildOverviews(overviewlist=[2, 4, 8, 16])
    ds = None
    del ds


def jsonreside(jsonPath, dnumber=0, jsonflag=False):
    with open(jsonPath, "r", encoding='utf-8') as f:
        json_str = f.read()
        your_dict = json.loads(json_str, strict=False)
        features = your_dict['features']
        newfeatures = []
        for i in (features):
            d = i['properties']['Value']
            if dnumber == 0:
                if d > 0:
                    newfeatures.append(i)
            else:
                if d == dnumber:
                    newfeatures.append(i)
        your_dict['features'] = newfeatures
        f.close()
    with open(jsonPath, "w", encoding='utf-8') as w:
        json.dump(your_dict, w)


def GridToVector(rasterfile, Geofile):
    data = gdal.Open(rasterfile, gdal.GA_ReadOnly)
    inband = data.GetRasterBand(1)
    drv = ogr.GetDriverByName('GeoJson')
    Polygon = drv.CreateDataSource(Geofile)
    prj = osr.SpatialReference()
    prj.ImportFromWkt(data.GetProjection())
    Polygon_layer = Polygon.CreateLayer(Geofile, srs=prj, geom_type=ogr.wkbMultiPolygon)
    newField = ogr.FieldDefn('Value', ogr.OFTInteger)
    Polygon_layer.CreateField(newField)
    gdal.FPolygonize(inband, None, Polygon_layer, 0)
    del data


def parseXmlParam(xmlPath):
    dom = xml.dom.minidom.parse(xmlPath)
    root = dom.documentElement
    logPath = root.getElementsByTagName('LogInfoFile')[0].childNodes[0].data
    print(logPath)
    Inputdata = root.getElementsByTagName('InputDataFile')[0].childNodes[0].data
    OutputDataFilePath = root.getElementsByTagName('OutputDataFilePath')[0].childNodes[0].data
    OutputDataFile = list()
    OutputDataFile.append(root.getElementsByTagName('OutputDataFile')[0].attributes['value'].value)
    coord_list = list()
    MINPloygon = 500
    HotShp = 'None'
    for i in root.getElementsByTagName('InversionArg'):
        if i.getAttribute("name") == "ClipBBOX":
            coord_str = i.getAttribute("value")
            print("1111")
            try:
                maxlon = float(coord_str.split(",")[2])
                maxlat = float(coord_str.split(",")[3])
                minlon = float(coord_str.split(",")[0])
                minlat = float(coord_str.split(",")[1])
                coord_list = [minlon, minlat, maxlon, maxlat]
            except:
                coord_list = []
        if i.getAttribute("name") == 'MINPloygon':
            try:
                MINPloygon = int(i.getAttribute("value"))
                print(f"耕地面积获取成功，修改为{MINPloygon}")
            except:
                print("最小耕地面积获取失败")
        if i.getAttribute("name") == 'HotShp':
            HotShp = i.getAttribute("value")
    print("获取coord_list成功")
    return (Inputdata, logPath, OutputDataFilePath, OutputDataFile, coord_list, MINPloygon, HotShp)


class UnicodeStreamFilter:
    global logfile

    def __init__(self, target):
        self.target = target
        self.encoding = 'utf-8'
        self.errors = 'replace'
        self.encode_to = self.target.encoding

    def write(self, s):
        if s == '\r' or s == '\n' or len(s) == 0:
            pass
        else:
            t = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime())
            logfile.write(t + "\t" + s + "\n")
            logfile.flush()

    def flush(self):
        logfile.flush()


import geopandas as gpd


def clip_shapefile(input_shp, output_shp, clip_shp, crs):
    gdf = gpd.read_file(input_shp)
    clip_gdf = gpd.read_file(clip_shp)
    if gdf.crs != clip_gdf.crs:
        gdf = gdf.to_crs(crs=crs)
    gdf_clipped = gpd.overlay(gdf, clip_gdf, how='intersection')
    gdf_clipped.to_file(output_shp, driver='ESRI Shapefile')


def get_raster_srs(raster_path):
    dataset = gdal.Open(raster_path)
    if dataset is None:
        raise ValueError(f"无法打开栅格影像: {raster_path}")
    return dataset.GetProjection()


def create_transformer(wgs84_srs, raster_srs):
    source_srs = osr.SpatialReference()
    source_srs.ImportFromEPSG(4326)
    target_srs = osr.SpatialReference()
    target_srs.ImportFromWkt(raster_srs)
    transformer = osr.CoordinateTransformation(source_srs, target_srs)
    return transformer


def convert_coordinates(wgs84_lon, wgs84_lat, transformer):
    wgs84_point = ogr.Geometry(ogr.wkbPoint)
    wgs84_point.AddPoint(wgs84_lon, wgs84_lat)
    target_point = wgs84_point.Clone()
    target_point.Transform(transformer)
    return target_point.GetX(), target_point.GetY()


def coordtransform(tif_file, coord_list):
    dataset = gdal.Open(tif_file)
    if dataset is None:
        raise Exception(f"Failed to open TIFF file: {tif_file}")
    projection = dataset.GetProjection()
    geotransform = dataset.GetGeoTransform()
    minx, pixel_width, x_rotation, maxy, y_rotation, pixel_height = geotransform
    maxx = minx + pixel_width * dataset.RasterXSize
    miny = maxy + pixel_height * dataset.RasterYSize
    extent = [minx, miny, maxx, maxy]
    with rasterio.open(tif_file) as src:
        transform = src.transform
        crs = src.crs.wkt
        src.close()
    transformer = create_transformer(None, projection)
    if -180 <= extent[0] <= 180 and -90 <= extent[1] <= 90:
        print(f"此时输入数据为wgs84坐标系，无需转换")
        pass
    else:
        for i in range(0, len(coord_list), 2):
            import utm
            x, y = convert_coordinates(coord_list[i + 1], coord_list[i], transformer)
            coord_list[i], coord_list[i + 1] = x, y
        print(f"transfrom转换完后的坐标为{coord_list}")
    print(extent)
    if len(coord_list) != 0:
        if coord_list[2] > extent[2]:
            coord_list[2] = extent[2]
            print("right")
        if coord_list[0] < extent[0]:
            coord_list[0] = extent[0]
            print("left")
        if coord_list[1] < extent[1]:
            coord_list[1] = extent[1]
            print("end")
        if coord_list[3] > extent[3]:
            coord_list[3] = extent[3]
            print("top")
    print(f"经过坐标转换后的coord_list:{coord_list}")
    dataset = None
    del dataset
    return crs, projection


def create_polygon(coord_list, shp_path, prj):
    driver = ogr.GetDriverByName("ESRI Shapefile")
    data_source = driver.CreateDataSource(shp_path)
    srs = osr.SpatialReference()
    srs.ImportFromWkt(prj)
    driver = ogr.GetDriverByName("ESRI Shapefile")

    shapefile_path = shp_path
    data_source = driver.CreateDataSource(shapefile_path)
    layer = data_source.CreateLayer("your_layer_name", srs, ogr.wkbPolygon)
    field_name = ogr.FieldDefn("id", ogr.OFTInteger)
    layer.CreateField(field_name)

    ring = ogr.Geometry(ogr.wkbLinearRing)
    ring.AddPoint(coord_list[0], coord_list[1])
    ring.AddPoint(coord_list[0], coord_list[3])
    ring.AddPoint(coord_list[2], coord_list[3])
    ring.AddPoint(coord_list[2], coord_list[1])
    ring.AddPoint(coord_list[0], coord_list[1])
    polygon = ogr.Geometry(ogr.wkbPolygon)
    polygon.AddGeometry(ring)

    feature = ogr.Feature(layer.GetLayerDefn())
    feature.SetGeometry(polygon)
    feature.SetField("id", 1)

    layer.CreateFeature(feature)

    del feature
    del data_source


def copyPrjTransToTif(resultPath, refPath):
    refDS = gdal.Open(refPath, 0)
    GeoT = refDS.GetGeoTransform()
    projection = refDS.GetProjectionRef()
    del refDS

    rltDS = gdal.Open(resultPath, 1)
    rltDS.SetGeoTransform(GeoT)
    rltDS.SetProjection(projection)
    del rltDS


def get_polygon(tifpath, jsonpath, result_png):
    imgx_ylist = list()
    with open(jsonpath, "r", encoding='utf-8') as f:
        json_str = f.read()
        your_dict = json.loads(json_str, strict=False)
        for j in your_dict['features']:
            temp_list = list()
            for m in j['geometry']['coordinates'][0]:
                ds_tif = gdal.Open(tifpath)
                G = ds_tif.GetGeoTransform()
                x = float(m[0])
                y = float(m[1])
                c = 0
                dv = G[1] * G[5] - G[2] * G[4]
                imgX = (int)((G[5] * x - G[2] * y - G[0] * G[5] + G[3] * G[2]) / dv)
                imgY = (int)(-(G[4] * x - G[1] * y - G[0] * G[4] + G[3] * G[1]) / dv)
                temp_list.append([imgX, imgY])
            imgx_ylist.append(temp_list)
            d = 0
    f.close()
    try:
        image = Image.open(tifpath)
    except:
        temimg = gdal.Open(tifpath)
        gdal_arr = temimg.ReadAsArray()
        array = np.rollaxis(gdal_arr, 0, 3)
        image = Image.fromarray(array, mode='RGB')
    draw = ImageDraw.Draw(image)
    for i in imgx_ylist:
        for j in range(2, len(i)):
            draw.line([(i[j - 2][0], i[j - 2][1]), (i[j - 1][0], i[j - 1][1]), (i[j][0], i[j][1])], fill=255, width=3)
    image.save(result_png)


def read_r_nir_band(rd_f):
    base_ds = gdal.Open(rd_f)
    base_proj = base_ds.GetProjection()
    base_trans = base_ds.GetGeoTransform()
    min_x = base_trans[0]
    max_y = base_trans[3]
    max_x = min_x + base_trans[1] * base_ds.RasterXSize
    min_y = max_y + base_trans[5] * base_ds.RasterYSize
    bands = get_spectral_bands(base_ds)
    red_data = base_ds.GetRasterBand(bands["red"])
    red_mat = red_data.ReadAsArray()
    nir_data = base_ds.GetRasterBand(bands["nir"])
    nir_mat = nir_data.ReadAsArray()
    return red_mat, nir_mat, base_proj, base_trans


def save_tif_img(path, pj, trs, mat):
    dim_len = len(mat.shape)
    if dim_len == 3:
        bs_rows, bs_cols, bs_num = mat.shape
    else:
        bs_num, (bs_rows, bs_cols) = 1, mat.shape
    driver = gdal.GetDriverByName('GTiff')
    sv_ds = driver.Create(path, bs_cols, bs_rows, bs_num, gdal.GDT_Float32)
    sv_ds.SetProjection(pj)
    sv_ds.SetGeoTransform(trs)
    if bs_num == 1:
        sv_ds.GetRasterBand(1).WriteArray(mat)
        sv_ds.FlushCache()
    else:
        for i in range(0, bs_num):
            sv_ds.GetRasterBand(i + 1).WriteArray(mat[:, :, i])
        sv_ds.FlushCache()


def read_mat_tf(tf_name):
    tf_data = gdal.Open(tf_name)
    tf_mat = tf_data.ReadAsArray()
    tf_mat_f = np.array(tf_mat, float)
    return tf_mat_f


def read_data_tf(tf_name):
    tf_data = gdal.Open(tf_name)
    proj_tf = tf_data.GetProjection()
    trans_tf = tf_data.GetGeoTransform()
    tf_mat = tf_data.ReadAsArray()
    tf_data_f = np.array(tf_mat, float)
    return tf_data_f, proj_tf, trans_tf


def ndvi_single_pixel(img_file, sav_file, f_name):
    print(f_name, 'is being processing')
    red_b, nir_b, img_proj, img_trans = read_r_nir_band(img_file)
    base_loc = f_name.find("R")
    base_name = f_name[0:base_loc]
    tif_f = base_name + "NDVI.tif"
    sav_file_full = os.path.join(sav_file, tif_f)
    if os.path.isfile(sav_file_full):
        os.remove(sav_file_full)

    red_f = np.array(red_b, float)
    nir_f = np.array(nir_b, float)

    (rows, cols) = red_b.shape
    ndvi_data = np.zeros((rows, cols))
    count = 0

    for row in range(0, rows):
        for col in range(0, cols):
            if (nir_f[row][col] + red_f[row][col]) != 0.0 and nir_f[row][col] is not None and red_f[row][col] is not None:
                ndvi_data[row][col] = (nir_f[row][col] - red_f[row][col]) / (nir_f[row][col] + red_f[row][col])
            else:
                ndvi_data[row][col] = None
                count += 1

    save_tif_img(sav_file_full, img_proj, img_trans, ndvi_data)
    print("Finished calculation of NDVI")
    print("The number of abnormal pixels are ", count)


def ndvi_batch_cal(imglist, dir_sav):
    img_num = len(imglist)
    print(img_num, "img files are found in calculation of NDVI")
    num_cal = 0
    for imgs_path in imglist:
        img_fn = os.path.basename(imgs_path)
        img_path = imgs_path
        sav_path = dir_sav
        ndvi_single_pixel(img_path, sav_path, img_fn)
        num_cal += 1
    print(num_cal, "files finished calculation of NDVI")


def pH_cal_pixel_r10(nd_dir, imglist, sav_path, index):
    nd_f = os.listdir(nd_dir)
    nd_name = nd_f[index]
    nd_path = os.path.join(nd_dir, nd_name)
    nd_f_mat, nd_f_pro, nd_f_trans = read_data_tf(nd_path)
    rows_nd_f = nd_f_mat.shape[0]
    cols_nd_f = nd_f_mat.shape[1]
    coefs_4b = np.array([8.5564, -0.5137, 0.8129, 0.0270, -0.2602])
    img_mat = np.ones((rows_nd_f, cols_nd_f, 5), dtype=float)
    rd_f = imglist[index]
    print(rd_f)
    rd_path = rd_f
    rd_mat = read_mat_tf(rd_path)
    if rd_mat.ndim != 3:
        raise ValueError("pH 反演需要多波段影像，当前输入只有单波段")
    peak = float(np.nanmax(np.abs(rd_mat)))
    if peak < 10.0:
        print(f"检测到输入影像为反射率量级 (max={peak:.4f})，自动放大 10000 倍转为 DN 值参与反演")
        rd_mat = rd_mat * 10000.0
    mat_de = rd_mat / 10000
    for bs in range(0, 4):
        img_mat[:, :, bs + 1] = mat_de[bs, :, :]
    count = 0
    ph_mat = np.zeros((rows_nd_f, cols_nd_f))
    for row in range(0, rows_nd_f):
        for col in range(0, cols_nd_f):
            if 0 < nd_f_mat[row][col] <= 0.15:
                vau_cal = np.sum(img_mat[row, col, :] * coefs_4b)
                ph_mat[row][col] = vau_cal
                count += 1
            else:
                ph_mat[row][col] = None
    base_loc = nd_name.find("NDVI")
    base_name = nd_name[0:base_loc]
    tif_f = base_name + "Ested_pH.tif"
    sav_file_full = os.path.join(sav_path, tif_f)
    if os.path.isfile(sav_file_full):
        os.remove(sav_file_full)
    save_tif_img(sav_file_full, nd_f_pro, nd_f_trans, ph_mat)
    print("finished calculation of pH")
    print("The number of valid pixels are ", count)


def pH_batch_cal(ndvi_dirs, imglist, sav_dir):
    ndvi_fs = os.listdir(ndvi_dirs)
    num_nd = len(ndvi_fs)
    img_fs = imglist
    num_img = len(img_fs)
    count = 0
    if num_nd != num_img:
        print('The NDVI files and IMG files are inconsistent')
        return
    else:
        print(num_nd, 'pairs of files are found in the estimation')
        for i in range(0, num_nd):
            ndvi_input = ndvi_fs[i]
            ndvi_p = os.path.join(ndvi_dirs, ndvi_input)
            img_input = img_fs[i]
            img_p = img_input
            sav_p = os.path.join(sav_dir, ndvi_input)
            path_ndvi = os.path.dirname(ndvi_p)
            path_img = imglist
            path_sv = os.path.dirname(sav_p)
            os.makedirs(path_sv, exist_ok=True)
            pH_cal_pixel_r10(path_ndvi, path_img, path_sv, i)
            count += 1
        print(count, 'pairs are finished in the estimation')


def img_pro(img_f, win_size, sav_f):
    rs_set = gdal.Open(img_f)
    cols = rs_set.RasterXSize
    rows = rs_set.RasterYSize
    pro = rs_set.GetProjection()
    geo = rs_set.GetGeoTransform()
    num_col = int(cols / win_size)
    num_row = int(rows / win_size)
    rem_col = cols % win_size
    rem_row = rows % win_size
    col_str = int(rem_col / 2)
    row_str = int(rem_row / 2)
    hv = int(win_size / 2)

    rs_data = rs_set.ReadAsArray()
    rs_mat = np.array(rs_data)
    rs_mat_m = np.nan_to_num(rs_mat)
    loc_mat = np.zeros((num_row * num_col, 1), dtype=float)

    for row in range(0, num_row):
        for col in range(0, num_col):
            temp_mat = rs_mat_m[row_str + row * win_size:row_str + (row + 1) * win_size,
                        col_str + col * win_size:col_str + (col + 1) * win_size]
            max_v = np.max(temp_mat)
            loc_mat[row * num_col + col][0] = max_v

    non_ind = np.nonzero(loc_mat)
    non_mat = loc_mat[non_ind]
    try:
        sel_v = non_mat.min()
    except:
        sel_v = 8
    print(sel_v)
    mod_mat = np.where(rs_mat_m > sel_v, 1, 0)
    save_tif_img(sav_f, pro, geo, mod_mat)
    print(sav_f, "is saved")


def bacth_pro(img_dir, win_s, sav_dir):
    files = os.listdir(img_dir)
    img_num = len(files)
    print(img_num, "ested imgs were found")
    num_p = 0
    for n in range(0, img_num):
        file_path = os.path.join(img_dir, files[n])
        img_file = file_path
        sav_path = sav_dir
        fname, ext = os.path.splitext(files[n])
        sv_f = fname + '_Pro.tif'
        sv_full = os.path.join(sav_path, sv_f)
        img_pro(img_file, win_s, sv_full)
        num_p += 1
    print(num_p, 'imgs are processed')


def bi_detect(bi_dir, de_dir):
    fs = os.listdir(bi_dir)
    f_1_path = os.path.join(bi_dir, fs[0])
    f_1_name = os.path.basename(f_1_path)
    bs_img_path = f_1_path
    bs_data, bs_proj, bs_trans = read_data_tf(bs_img_path)
    f_2_path = os.path.join(bi_dir, fs[1])
    f_2_name = os.path.basename(f_2_path)
    det_img_path = f_2_path
    det_data = read_mat_tf(det_img_path)
    diff_mat = np.abs(det_data - bs_data)
    mat_m = np.maximum(diff_mat, 0)
    base_loc = f_1_name.find("Est")
    det_loc = f_2_name.find("Est")
    sav_n = f_1_name[0:base_loc] + f_2_name[det_loc - 17:det_loc] + "Detect.tif"
    sav_path = os.path.join(de_dir, sav_n)
    save_tif_img(sav_path, bs_proj, bs_trans, mat_m)
    print("temporal images processed")


def det_img_pro(img_f, win_size, sav_f):
    rs_set = gdal.Open(img_f)
    cols = rs_set.RasterXSize
    rows = rs_set.RasterYSize
    pro = rs_set.GetProjection()
    geo = rs_set.GetGeoTransform()
    num_col = int(cols / win_size)
    num_row = int(rows / win_size)
    rem_col = cols % win_size
    rem_row = rows % win_size
    col_str = int(rem_col / 2)
    row_str = int(rem_row / 2)
    rs_data = rs_set.ReadAsArray()
    rs_mat = np.array(rs_data)
    rs_mat_m = np.nan_to_num(rs_mat)
    new_mat = rs_mat_m
    new_mat[0:row_str, 0:cols] = 0
    new_mat[rows - row_str:rows, 0:cols] = 0
    new_mat[0:rows, 0:col_str] = 0
    new_mat[0:rows, cols - col_str:cols] = 0
    thre = win_size * win_size * 0.60
    for row in range(0, num_row):
        for col in range(0, num_col):
            temp_mat = rs_mat_m[row_str + row * win_size:row_str + (row + 1) * win_size,
                        col_str + col * win_size:col_str + (col + 1) * win_size]
            sum_v = np.sum(temp_mat)
            if sum_v < thre:
                new_mat[row_str + row * win_size:row_str + (row + 1) * win_size,
                col_str + col * win_size:col_str + (col + 1) * win_size] = 0

    save_tif_img(sav_f, pro, geo, new_mat)
    print(sav_f, "is saved")


def det_pro(img_dir, win_s, sav_dir, sv_f):
    f_name = os.listdir(img_dir)[0]
    img_path = os.path.join(img_dir, f_name)
    fname, ext = os.path.splitext(f_name)
    sv_path = os.path.join(sav_dir, sv_f)
    det_img_pro(img_path, win_s, sv_path)
    return sv_path


def Warp(intput_file, shp_path, out_file):
    input_raster = gdal.Open(intput_file)
    result = gdal.Warp(
        out_file,
        input_raster,
        format='GTiff',
        cutlineDSName=shp_path,
        cropToCutline=True,
        dstNodata=0
    )
    del result


def runtask(data):
    docker_path = os.path.dirname(__file__)
    img_in_tifs = data[0]
    imglist = img_in_tifs.split("|")
    templist = data[4]
    today = datetime.datetime.today()
    result_dir = data[2] + fr"/{today.year}_{today.month}_{today.day}_{today.hour}_{today.minute}_{today.second}"
    os.makedirs(result_dir, exist_ok=True)
    print("输入影像框{inpulist}")
    for file in imglist:
        try:
            coord_list = copy.deepcopy(templist)
            print(f"coord_list:{coord_list}")
            img_in_path = file
            crs, projection = coordtransform(img_in_path, coord_list)
            imgname = img_in_path.split("/")[-1]
            shp_path = os.path.join(result_dir, os.path.splitext(imgname)[0] + ".shp")
            print("获取裁剪范围矢量shp")
            create_polygon(coord_list, shp_path, projection)
            out_file = os.path.join(result_dir, os.path.splitext(imgname)[0] + f"_warp{os.path.splitext(imgname)[1]}")
            filePath = img_in_path
            if os.path.splitext(out_file)[1] == ".tif":
                try:
                    Warp(filePath, shp_path, out_file)
                except:
                    if os.path.exists(out_file):
                        os.remove(out_file)
                    if gdal.Warp(out_file, filePath, format="GTiff", outputBounds=coord_list) is None:
                        raise RuntimeError("gdalwarp 裁剪失败")
                print(f"输入tif{img_in_path}剪裁成功，结果tif为{out_file}")
            else:
                clip_shapefile(file, out_file, shp_path, crs)
                print("输入影像shp裁剪成功")
            imglist[imglist.index(img_in_path)] = out_file
        except Exception as e:
            print(f"报错原因{e} \n"
                  f"ClipBBOX为空，不做剪裁")
    time_Str = datetime.datetime.today().strftime("%Y-%m-%d_%H_%M_%S")
    main_dir = os.path.join(docker_path, time_Str)
    ndvi_sv_dir = fr"{main_dir}/NDVI_files"
    os.makedirs(ndvi_sv_dir, exist_ok=True)
    ndvi_batch_cal(imglist, ndvi_sv_dir)
    est_sv_dir = fr"{main_dir}/Est_files"
    os.makedirs(est_sv_dir, exist_ok=True)
    pH_batch_cal(ndvi_sv_dir, imglist, est_sv_dir)
    dir_pro = fr'{main_dir}/Pro_files'
    os.makedirs(dir_pro, exist_ok=True)
    sz_1 = 11
    bacth_pro(est_sv_dir, sz_1, dir_pro)
    sv_dir = fr'{main_dir}/Det_files'
    os.makedirs(sv_dir, exist_ok=True)
    bi_detect(dir_pro, sv_dir)
    pro_sv = result_dir
    os.makedirs(pro_sv, exist_ok=True)
    sz_2 = 11
    result_tif = det_pro(sv_dir, sz_2, pro_sv, data[3][0])
    print("将输出结果投影坐标系转换为4326形式")
    tif_4326 = os.path.splitext(result_tif)[0] + "_4326.tif"
    ds = gdal.Open(result_tif)
    if ds is None:
        raise RuntimeError(f"GDAL 无法打开源文件用于重投影: {result_tif}")
    gdal.Warp(tif_4326, ds, dstSRS='EPSG:4326', format='GTiff')
    ds = None
    if not os.path.exists(tif_4326) or os.path.getsize(tif_4326) == 0:
        raise RuntimeError("EPSG:4326 重投影失败: 输出文件未生成")
    print("[result_tif]" + tif_4326)
    png_4326 = tif_4326.replace(".tif", ".png")
    tif_to_png(tif_4326, png_4326)
    print("进行png图片生成")
    print("[result_png]" + png_4326)
    jsonflag = False
    result_json = tif_4326.replace(".tif", ".geojson")
    GridToVector(tif_4326, result_json)
    jsonreside(result_json, jsonflag)
    resultsrc_tif = tif_4326.replace('.tif', "_src.tif")
    if jsonflag == False:
        print("进行矢量多边型图片生成")
        get_polygon(tif_4326, result_json, resultsrc_tif)
        copyPrjTransToTif(resultsrc_tif, tif_4326)
        print("进行数据抽稀处理")
        resultsrc_json = resultsrc_tif.replace(".tif", ".geojson")
        GridToVector(resultsrc_tif, resultsrc_json)
        jsonreside(resultsrc_json, 1, jsonflag)
        print("[result_json]" + resultsrc_json)
        print("json数据格式处理已经完成")
    else:
        print("[result_json]" + result_json)
        print("json数据格式处理已经完成")
    return True


if __name__ == "__main__":
    try:
        data = parseXmlParam(sys.argv[1])
    except Exception as e:
        print("读取XML配置失败@" + str(e))
        exit(0)
    if len(sys.argv) == 3 and sys.argv[2] == "debug":
        pass
    else:
        logPath = data[1]
        docker_path_2 = os.path.dirname(__file__)
        if not os.path.exists(os.path.dirname(logPath)):
            os.makedirs(os.path.dirname(logPath))
        logfile = open(logPath, 'w+')
        sys.stdout = UnicodeStreamFilter(sys.stdout)
    print("开始计算")
    Begin_Time = datetime.datetime.today()
    Work_Status = 2
    try:
        try:
            flag = runtask(data)
        except:
            flag = False
            print("需要输入两张同区域同分辨率同投影坐标系的不同时相影像")
        if flag:
            print("SUCCESS")
            Work_Status = 4
        else:
            print("FAIL")
            Work_Status = 3
    except Exception as e:
        print("执行错误，" + str(e))
        print("FAIL")
    End_Time = datetime.datetime.today()
    Use_Time = int((End_Time - Begin_Time).total_seconds())
    datatoRSdb(Begin_Time, End_Time, Use_Time, Work_Status, data[0].split("|")[0], data[1])
