import os
import sys
import uuid
import logging
from pathlib import Path

import numpy as np
import shutil
import datetime
import time
import json
import xml.dom.minidom
import tqdm
import math
import copy

from osgeo import gdal, osr, ogr
from tqdm import tqdm, trange
from pyproj import CRS, Transformer
import rasterio
from PIL import Image, ImageDraw

from apps.foundation.geo.spectral import get_spectral_bands


def getFiles(path, suffix):
    return [os.path.join(root, file) for root, dirs, files in os.walk(path) for file in files if file.endswith(suffix)]


def tif_to_png(input_path, output_path, max_dim=None):
    try:
        ds = gdal.Open(input_path)
        if ds is None:
            print(f"无法打开: {input_path}")
            return
        band = ds.GetRasterBand(1)
        data = band.ReadAsArray()
        data = data.astype(np.float32)
        data = (data - data.min()) / (data.max() - data.min() + 1e-10) * 255
        data = data.astype(np.uint8)
        if max_dim and max(data.shape) > max_dim:
            factor = int(np.ceil(max(data.shape) / max_dim))
            rows, cols = data.shape
            h2, w2 = rows - rows % factor, cols - cols % factor
            data = data[:h2, :w2].reshape(h2 // factor, factor, w2 // factor, factor).mean(axis=(1, 3)).astype(np.uint8)
        image = Image.fromarray(data, mode='L')
        image.save(output_path, "PNG")
        ds = None
        print(f"成功将 {input_path} 转换为 {output_path}")
    except Exception as e:
        print(f"转换失败: {e}")

def datatoRSdb(Begin_Time, End_Time, Use_Time, Work_Status, InputFileNames, Log_File_Name):
    import pymysql
    # 获取数据库连接
    dbConn = pymysql.connect(host=hostname,
                             port=portcode,
                             user=username,
                             password=password,
                             database=database,
                             # charset='utf8',
                             cursorclass=pymysql.cursors.DictCursor)
    # 国际时间
    cursor = dbConn.cursor()
    # a = time.localtime()
    # current_time =
    InputFileNames =os.path.basename(InputFileNames)
    current_time = int(datetime.datetime.today().timestamp())
#    pngname = pngpath.split("/")[-1]
#    jsonname = jsonpath.split("/")[-1]
    # 找出表中最大数据ID
    # SELECT_sql = "SELECT MAX(ID) FROM work_flow_product"
    # INSERT_sql = f"""INSERT IGNORE INTO `work_flow_info_main`(`Work_flow_Name_EN`, `Work_flow_Name_CN`,`Work_flow_Template_ID`, `Satellite_Name`,
    #              `Sensor_Name`,`Work_Pattern`,`Work_Status`,`Begin_Time`,`End_Time`,`Use_Time`,`InputFileNames`,
    #              `Log_File_Name`,`GroupId`,`file_date`,`Execute_Order`,`OS_Platform`) VALUES (%s, %s, %s, %s, %s,
    #              "%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"""
    # insert_list = [(f"{os.path.basename(InputFileNames)}_{current_time}", "围海养殖",  3401, "GF2", "MSI", "1", 4, Begin_Time,
    #                 End_Time, Use_Time, InputFileNames,
    #                 Log_File_Name, 1, 'null', 0, 0)]
    INSERT_sql = f"""INSERT IGNORE INTO `work_flow_info_main`(`Work_flow_Name_EN`, `Work_flow_Name_CN`,`Work_flow_Template_ID`,`Satellite_Name`,
                    `Sensor_Name`,`Work_Pattern`,`Work_Status`,`Begin_Time`,`End_Time`,`Use_Time`,`InputFileNames`,`Log_File_Name`
                    ) VALUES (%s, %s, %s, %s,%s, %s,%s, %s, %s,%s,%s,%s)"""
    insert_list = [(f"{os.path.splitext(InputFileNames)[0]}_{current_time}", "草地破坏",  3404, "S2A", "MSI", 1,Work_Status, Begin_Time,
                    End_Time, Use_Time,InputFileNames,Log_File_Name)]

    # try:
       # 执行 SQL语句
       # cursor.execute(INSERT_sql)
       # 插入sql语句
    res = cursor.executemany(INSERT_sql, insert_list)
       # print(res)  # 3
    # except:
       # 回滚
       # dbConn.rollback()
       # print("插入失败")
    # finally:
    dbConn.commit()
    # 释放资源
    cursor.close()
    dbConn.close()



def Show_Progress(percent, msg, tag):
    if 25 <= percent*100 <= 26:
        print("进度：" + "%.2f" % (percent*100) + "%")
    if 50 <= percent*100 <= 51:
        print("进度：" + "%.2f" % (percent*100) + "%")
    if 75 <= percent*100 <= 76:
        print("进度：" + "%.2f" % (percent*100) + "%")


#### 坐标转换
def Projection_Transform(path_input1, path_output1):
    """
    :param path_input1: 待转换的数据路径
    :param path_output1: 转换后的数据路径
    :return: None
    """
    ds_input = gdal.Open(path_input1, 1)  # 打开数据集dataset

    ds = gdal.Warp(path_output1, ds_input, dstSRS="EPSG:4326", targetAlignedPixels=True)

    # 输出路径、输入影像、目标投影、重采样方法(最邻近内插\双线性内插\三次卷积等)、回调函数
    ds.BuildOverviews(overviewlist=[2, 4, 8, 16])
    # 创建金字塔
    ds = None
    del ds


### 去除对应的外框正方形
def jsonreside(jsonPath, dnumber=0,jsonflag=False):
    with open(jsonPath, "r", encoding='utf-8') as f:  # 'r'读  打开文件读，并关闭；jf是json文件；json文件的对象在{}中，数组在【】中
        json_str = f.read()  # f.read（）读取文件，返回给json_str
        your_dict = json.loads(json_str, strict=False)  # json格式转python格式（字符串解码成字典），
        features = your_dict['features']  # label保存在shapes属性里面
        label = 0
        # a = len(shapes)
        # b = len(shapes[label]["points"])
        newfeatures = []
        for i in (features):
            d = i['properties']['Value']
            if dnumber == 0:
                if d > 0:
                    newfeatures.append(i)
            else:
                if d == dnumber:
                    # coordlist = i['geometry']['coordinates'][0]
                    ####获取最大的四至范围
                    # min_lon = float('inf')
                    # min_lat = float('inf')
                    # max_lon = float('-inf')
                    # max_lat = float('-inf')
                    ### 将特征点集合大于10的进行抽稀处理
                    # if len(coordlist) >= 20:
                    #     templist = list()
                    #     step = int(len(coordlist) / 20)
                    #     for j in range(len(coordlist)):
                    #         if j % step == 0:
                    #         ###
                    #         # lon, lat = coordlist[j]
                    #         # min_lon = min(min_lon, lon)
                    #         # min_lat = min(min_lat, lat)
                    #         # max_lon = max(max_lon, lon)
                    #         # max_lat = max(max_lat, lat)
                    #             templist.append(coordlist[j])
                    #     # regeist_coordlist = [[min_lon, min_lat],[min_lon, max_lat], [max_lon, max_lat],
                    #     #                      [max_lon, min_lat],[min_lon, min_lat]]
                    #     i['geometry']['coordinates'][0] = templist
                    newfeatures.append(i)
        your_dict['features'] = newfeatures
        f.close()
    with open(jsonPath, "w", encoding='utf-8') as w:
        json.dump(your_dict, w)


# 栅格转换为GeoJson
def GridToVector(rasterfile, Geofile):
    data = gdal.Open(rasterfile, gdal.GA_ReadOnly)
    inband = data.GetRasterBand(1)
    drv = ogr.GetDriverByName('GeoJson')
    Polygon = drv.CreateDataSource(Geofile)
    prj = osr.SpatialReference()
    prj.ImportFromWkt(data.GetProjection())  ## 使用栅格的投影信息
    Polygon_layer = Polygon.CreateLayer(Geofile, srs=prj, geom_type=ogr.wkbMultiPolygon)
    newField = ogr.FieldDefn('Value', ogr.OFTInteger)
    Polygon_layer.CreateField(newField)
    gdal.FPolygonize(inband, None, Polygon_layer, 0)
    del data


def degraded_grassland_to_geojson(tif_path, geojson_path, mask_path=None, threshold=0.30,
                                  max_dim=1024, simplify_tol=0.00005, min_px=4):
    """草地掩膜内低覆盖（退化）区域矢量化 -> 单类 GeoJSON（Value=1）。

    单时相植被覆盖度不区分地类，建筑/水体/裸地等低覆盖地物会被误标为"低覆盖"；
    本函数结合草地掩膜（outdes.shp）把标记限制在草地范围内，覆盖度 < threshold
    （默认 30%）的区域判为退化草地，输出单类图斑（Value=1），与 runtask 破坏标记结构一致。

    连续栅格直接 FPolygonize 会产生大量碎片多边形；先对退化二值图按块取多数
    （block-majority）粗化到 max_dim 以内限制碎片数量，矢量化后抽稀顶点并剔除
    小于 min_px 个（粗化后）像元的碎片。掩膜 outdes.shp 由 create_shp 生成、
    与输入 TIF 同 CRS；本函数用 RasterizeLayer 将掩膜烧录到本栅格网格（同 CRS
    仅轴序差异时经 SetAxisMappingStrategy 归一化，异 CRS 用 CoordinateTransformation
    重投影），掩膜外像元不参与退化判定。掩膜未覆盖本影像时输出空 geojson。

    注意：整幅读入内存（与模块内既有函数一致），超大栅格需控制输入尺寸；
    粗化后栅格东/南边缘最多截断数像元。
    """
    src = gdal.Open(tif_path, gdal.GA_ReadOnly)
    if src is None:
        raise RuntimeError(f"无法打开栅格: {tif_path}")
    band = src.GetRasterBand(1)
    arr = band.ReadAsArray().astype(np.float32)
    nodata = band.GetNoDataValue()
    proj = src.GetProjection()
    trans = list(src.GetGeoTransform())
    rows, cols = src.RasterYSize, src.RasterXSize
    src = None

    # 草地掩膜限制：把掩膜栅格化到本栅格网格，掩膜外像元置 NaN。
    # 不用 gdal.Warp cutline：掩膜多边形重叠时其内部拓扑合并会抛 TopologyException
    # 导致掩膜失效（掩膜外不被置 NaN），栅格化按多边形逐扫描线烧录更稳健。
    if mask_path:
        mask_ds = ogr.Open(mask_path)
        if mask_ds is None:
            raise RuntimeError(f"无法打开草地掩膜: {mask_path}")
        src_layer = mask_ds.GetLayer()
        tgt_srs = osr.SpatialReference()
        tgt_srs.ImportFromWkt(proj)
        tgt_srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
        src_srs = src_layer.GetSpatialRef()
        if src_srs is not None:
            src_srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
        layer = src_layer
        if src_srs is not None and not src_srs.IsSame(tgt_srs):
            # 掩膜与栅格坐标系不同才重投影。同一 CRS 仅 axis-order 元数据差异时
            # IsSame 也可能为假，已用 SetAxisMappingStrategy 归一化避免误判。
            ct = osr.CoordinateTransformation(src_srs, tgt_srs)
            mask_mem = ogr.GetDriverByName("Memory").CreateDataSource("mask_reproj")
            layer = mask_mem.CreateLayer("mask", srs=tgt_srs, geom_type=ogr.wkbUnknown)
            failed = 0
            total = 0
            for feat in src_layer:
                g = feat.GetGeometryRef()
                if g is None:
                    continue
                total += 1
                g2 = g.Clone()
                if g2.Transform(ct) != ogr.OGRERR_NONE:
                    failed += 1
                    continue
                nf = ogr.Feature(layer.GetLayerDefn())
                nf.SetGeometry(g2)
                layer.CreateFeature(nf)
            if failed:
                print(f"警告: 草地掩膜 {failed}/{total} 个要素重投影失败")
        mask_raster = gdal.GetDriverByName("MEM").Create("", cols, rows, 1, gdal.GDT_Byte)
        mask_raster.SetGeoTransform(tuple(trans))
        mask_raster.SetProjection(proj)
        b = mask_raster.GetRasterBand(1)
        b.Fill(0)
        gdal.RasterizeLayer(mask_raster, [1], layer, burn_values=[1])
        mask_arr = b.ReadAsArray()
        if int(mask_arr.sum()) == 0:
            print(f"警告: 草地掩膜未覆盖本影像范围，退化 geojson 将为空: {mask_path}")
        mask_raster = None
        mask_ds = None
        arr = np.where(mask_arr == 1, arr, np.nan).astype(np.float32)
        nodata = None  # 掩膜后无效像元统一为 NaN

    # 无效像元（NaN / nodata）统一置 NaN
    invalid = np.isnan(arr)
    if nodata is not None:
        invalid |= (arr == nodata)
    if invalid.any():
        arr = np.where(invalid, np.nan, arr)

    # 退化判定：有效像元中覆盖度 < threshold 置 1，否则 0；无效像元置 NaN
    degraded = np.zeros(arr.shape, dtype=np.float32)
    ok = ~np.isnan(arr)
    degraded[ok] = np.where(arr[ok] < threshold, 1.0, 0.0)
    degraded[~ok] = np.nan

    # 粗化（block-majority）：块内有效像元退化占比 >= 0.5 判为退化块；全无效块视为掩膜
    rows, cols = degraded.shape
    factor = int(np.ceil(max(rows, cols) / max_dim))
    if factor > 1:
        h2, w2 = rows - rows % factor, cols - cols % factor
        if h2 // factor == 0 or w2 // factor == 0:
            factor = 1  # 极端宽高比兜底：小边不足一个 block 时不粗化
        else:
            d = degraded[:h2, :w2].reshape(h2 // factor, factor, w2 // factor, factor)
            valid_cnt = (~np.isnan(d)).sum(axis=(1, 3))
            deg_cnt = np.where(np.isnan(d), 0.0, d).sum(axis=(1, 3))
            frac = np.divide(deg_cnt, valid_cnt, out=np.full(valid_cnt.shape, np.nan), where=valid_cnt > 0)
            binned = np.where(np.isnan(frac), np.nan, np.where(frac >= 0.5, 1.0, 0.0))
            rows, cols = binned.shape
            trans[1] *= factor  # 像素宽
            trans[5] *= factor  # 像素高（负号保持方向）
    else:
        binned = degraded

    binned = binned.astype(np.float32)
    nan_mask = np.isnan(binned)
    binned = np.where(nan_mask, 0.0, binned)
    valid = np.where(nan_mask, 0, 255).astype(np.uint8)

    mem_ds = gdal.GetDriverByName("MEM").Create("", cols, rows, 2, gdal.GDT_Float32)
    mem_ds.SetGeoTransform(tuple(trans))
    mem_ds.SetProjection(proj)
    b_band = mem_ds.GetRasterBand(1)
    b_band.WriteArray(binned)
    b_band.FlushCache()
    m_band = mem_ds.GetRasterBand(2)
    m_band.WriteArray(valid)
    m_band.FlushCache()

    srs = osr.SpatialReference()
    srs.ImportFromWkt(proj)
    mem_vec = ogr.GetDriverByName("Memory").CreateDataSource("degraded")
    layer = mem_vec.CreateLayer("degraded", srs=srs, geom_type=ogr.wkbMultiPolygon)
    layer.CreateField(ogr.FieldDefn("Value", ogr.OFTInteger))
    gdal.FPolygonize(b_band, m_band, layer, 0, [], callback=None)

    if simplify_tol > 0:
        for feat in layer:
            geom = feat.GetGeometryRef()
            if geom is not None:
                feat.SetGeometry(geom.SimplifyPreserveTopology(simplify_tol))
                layer.SetFeature(feat)

    # 仅保留退化类（Value==1），并按 min_px 过滤小碎片
    min_area = min_px * abs(trans[1]) * abs(trans[5]) if min_px > 0 else 0.0
    filtered = ogr.GetDriverByName("Memory").CreateDataSource("degraded_filtered")
    flayer = filtered.CreateLayer("degraded", srs=srs, geom_type=ogr.wkbMultiPolygon)
    flayer.CreateField(ogr.FieldDefn("Value", ogr.OFTInteger))
    for feat in layer:
        if feat.GetField("Value") != 1:
            continue
        geom = feat.GetGeometryRef()
        if geom is not None and geom.GetArea() >= min_area:
            flayer.CreateFeature(feat)
    layer = flayer

    out_ds = ogr.GetDriverByName("GeoJSON").CreateDataSource(geojson_path)
    out_ds.CopyLayer(layer, "degraded", options=["COORDINATE_PRECISION=5"])
    out_ds = None
    mem_vec = None
    mem_ds = None
    return geojson_path

# 解析算法XML配置文件，获取输入、输出等信息
def parseXmlParam(xmlPath):
    dom = xml.dom.minidom.parse(xmlPath)
    root = dom.documentElement
    # inputs = root.getElementsByTagName('InputDataFile')[0].childNodes[0].data
    # root2 = root.getElementsByTagName('InversionArgs')[0]
    # arrInputs = inputs.split("|")
    # outDir = root.getElementsByTagName('OutputDataFilePath')[0].childNodes[0].data
    # outName = root.getElementsByTagName('OutputDataFile')[0].getAttribute("value")
    logPath = root.getElementsByTagName('LogInfoFile')[0].childNodes[0].data
    print(logPath)
    # 输入数据
    Inputdata = root.getElementsByTagName('InputDataFile')[0].childNodes[0].data
    # Inputshape = root.getElementsByTagName('InputDataFile')[0].childNodes[0].data.split("|")[1]
    # # 文件存储目录
    OutputDataFilePath = root.getElementsByTagName('OutputDataFilePath')[0].childNodes[0].data
    # # 对应的文件存储名
    OutputDataFile = list()
    OutputDataFile.append(root.getElementsByTagName('OutputDataFile')[0].attributes['value'].value)
    # OutputDataFile.append(root.getElementsByTagName('OutputDataFile')[2].attributes['value'].value)
    coord_list = list()
    MINPloygon = 500
    HotShp = 'None'
    Grassflag =False
    GrassPath = ''
    judgefuction= 'false'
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
        if i.getAttribute("name") == 'GrassPath':
            try:
                GrassPath = i.getAttribute("value")
                if GrassPath.find("None")<0:
                    Grassflag = True
                print(f"草地掩膜数据获取成功，修改为{GrassPath}")
            except:
                # GrassPath = ""
                print("草地掩膜数据获取失败")
        if i.getAttribute("name") == 'Areaname':
            Areaname = i.getAttribute("value")
        if i.getAttribute("name") == 'judgefuction':
            judgefuction = i.getAttribute("value")
    print("获取coord_list成功")
    return (Inputdata,logPath,OutputDataFilePath,OutputDataFile,coord_list,GrassPath,Grassflag,Areaname,judgefuction)


class UnicodeStreamFilter:
    global logfile
    def __init__(self, target):
        self.target = target
        self.encoding = 'utf-8'
        self.errors = 'replace'
        self.encode_to = self.target.encoding
    def write(self, s):
        if s=='\r' or s=='\n' or len(s) == 0:
            pass
        else:
            t = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime())
            logfile.write(t +"\t"+s+"\n")
            logfile.flush()
    def flush(self):
        logfile.flush()


import geopandas as gpd
def clip_shapefile(input_shp, output_shp, clip_shp,crs):
    # input_shp = 'path/to/your/input.shp'
    gdf = gpd.read_file(input_shp)

    # 读取裁剪多边形SHP文件（或者你可以手动定义一个多边形）
    # clip_shp = 'path/to/your/clip_polygon.shp'
    clip_gdf = gpd.read_file(clip_shp)

    # 确保裁剪多边形和输入SHP文件具有相同的坐标参考系（CRS）
    # 如果不匹配，你需要使用to_crs()方法进行转换
    if gdf.crs != clip_gdf.crs:
        gdf = gdf.to_crs(crs=crs)

        # 使用geopandas的overlay方法裁剪SHP文件
    # how='intersection'表示只保留输入SHP文件和裁剪多边形相交的部分
    gdf_clipped = gpd.overlay(gdf, clip_gdf, how='intersection')

    # 保存裁剪后的SHP文件
    # output_shp = 'path/to/your/output_clipped.shp'
    gdf_clipped.to_file(output_shp, driver='ESRI Shapefile')
    # return output_shp


def get_raster_srs(raster_path):
    dataset = gdal.Open(raster_path)
    if dataset is None:
        raise ValueError(f"无法打开栅格影像: {raster_path}")

    return dataset.GetProjection()


def create_transformer(wgs84_srs, raster_srs):
    source_srs = osr.SpatialReference()
    source_srs.ImportFromEPSG(4326)  # WGS84的EPSG代码为4326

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


##坐标范围转换
def coordtransform(tif_file, coord_list):
    dataset = gdal.Open(tif_file)
    if dataset is None:
        raise Exception(f"Failed to open TIFF file: {tif_file}")
    projection = dataset.GetProjection()
    ### 获取影像的四至范围修改裁剪的经纬度坐标
    geotransform = dataset.GetGeoTransform()
    # 提取仿射变换参数
    minx, pixel_width, x_rotation, maxy, y_rotation, pixel_height = geotransform
    # 由于我们假设没有旋转（x_rotation和y_rotation为0），
    # 可以直接计算影像的四至范围
    maxx = minx + pixel_width * dataset.RasterXSize
    miny = maxy + pixel_height * dataset.RasterYSize
    extent = [minx, miny, maxx, maxy]
    # # 获取TIFF文件的投影信息并转换为空间参考系统对象
    # tif_srs = osr.SpatialReference(dataset.GetProjection())
    with rasterio.open(tif_file) as src:
        # 获取投影信息
        transform = src.transform
        crs = src.crs.wkt
        src.close()
    # 定义WGS84坐标系
    # 创建转换器对象
    transformer = create_transformer(None, projection)
    # 创建坐标转换对象
    # 定义一个WGS84经纬度坐标点
    # 转换坐标
    # 注意：TransformPoint返回的是一个元组，其中第四个元素是z值（通常对于地理坐标是0）
    # 前三个元素是转换后的坐标（x, y, 可能还有z，但z通常被忽略）
    if -180 <= extent[0] <= 180 and -90 <= extent[1] <= 90:
        print(f"此时输入数据为wgs84坐标系，无需转换")
        pass
    else:
        for i in range(0, len(coord_list), 2):
            import utm
            # # 示例经纬度
            # latitude = 39.984702
            # longitude = 116.318417
            # 将经纬度转换为 UTM 坐标
            # utm_coordinates = utm.from_latlon(coord_list[1], coord_list[0])
            x, y = convert_coordinates(coord_list[i+1], coord_list[i], transformer)
            #if not success:
                #raise Exception("Coordinate transformation failed")
            # 打印转换后的坐标
            # print(f"Converted coordinates: X={utm_coordinates[1]}, Y={utm_coordinates[0]}")
            coord_list[i], coord_list[i+1] = x, y
        print(f"transfrom转换完后的坐标为{coord_list}")
    print(extent)
    ###判断经纬度四至范围
    # for i in range(len(extent)):
    if len(coord_list) != 0:
        ### 横向右边超出
        if coord_list[2] > extent[2]:
            coord_list[2] = extent[2]
            print("right")
        #### 横向作左边超出
        if coord_list[0] < extent[0]:
            coord_list[0] = extent[0]
            print("left")
        #### 纵向底部超出
        if coord_list[1] < extent[1]:
            coord_list[1] = extent[1]
            print("end")
        #### 纵向顶部超出
        if coord_list[3] > extent[3]:
            coord_list[3] = extent[3]
            print("top")
    print(f"经过坐标转换后的coord_list:{coord_list}")
    # 清理资源
    dataset = None  # 让GDAL自动处理资源释放
    del dataset
    return crs, projection


def create_polygon(coord_list, shp_path, prj):
    ## 生成线矢量文件 ##
    driver = ogr.GetDriverByName("ESRI Shapefile")
    data_source = driver.CreateDataSource(shp_path)  ## shp文件名称
    srs = osr.SpatialReference()
    srs.ImportFromWkt(prj)  ## 空间参考：WGS84
    driver = ogr.GetDriverByName("ESRI Shapefile")

    # 创建Shapefile数据源并添加图层
    shapefile_path =shp_path
    data_source = driver.CreateDataSource(shapefile_path)
    layer = data_source.CreateLayer("your_layer_name", srs, ogr.wkbPolygon)
    # 创建字段（可根据需求添加更多字段）
    field_name = ogr.FieldDefn("id", ogr.OFTInteger)
    layer.CreateField(field_name)

    # 创建多边形的环
    ring = ogr.Geometry(ogr.wkbLinearRing)
    ring.AddPoint(coord_list[0], coord_list[1])
    ring.AddPoint(coord_list[0], coord_list[3])
    ring.AddPoint(coord_list[2], coord_list[3])
    ring.AddPoint(coord_list[2], coord_list[1])
    ring.AddPoint(coord_list[0], coord_list[1])
    # 创建多边形
    polygon = ogr.Geometry(ogr.wkbPolygon)
    polygon.AddGeometry(ring)

    # 创建要素并设置几何和属性
    feature = ogr.Feature(layer.GetLayerDefn())
    feature.SetGeometry(polygon)
    feature.SetField("id", 1)

    # 将要素添加到图层
    layer.CreateFeature(feature)

    # 清理资源
    del feature
    del data_source


def copyPrjTransToTif(resultPath,refPath):
    refDS = gdal.Open(refPath,0)
    GeoT = refDS.GetGeoTransform()
    projection = refDS.GetProjectionRef()
    del refDS

    # png结果读取
    rltDS = gdal.Open(resultPath, 1)
    rltDS.SetGeoTransform(GeoT)
    rltDS.SetProjection(projection)
    del rltDS


def get_polygon(tifpath, jsonpath, result_png):
    imgx_ylist = list()
    with open(jsonpath, "r", encoding='utf-8') as f:  # 'r'读  打开文件读，并关闭；jf是json文件；json文件的对象在{}中，数组在【】中
        json_str = f.read()  # f.read（）读取文件，返回给json_str
        your_dict = json.loads(json_str, strict=False)
        for j in your_dict['features']:
            temp_list = list()
            for m in j['geometry']['coordinates'][0]:
                ds_tif = gdal.Open(tifpath)
                G = ds_tif.GetGeoTransform()
                x = float(m[0])  # 经度
                y = float(m[1])  # 纬度
                c = 0
                dv = G[1] * G[5] - G[2] * G[4]
                imgX = (int)((G[5] * x - G[2] * y - G[0] * G[5] + G[3] * G[2]) / dv)
                imgY = (int)(-(G[4] * x - G[1] * y - G[0] * G[4] + G[3] * G[1]) / dv)
                temp_list.append([imgX, imgY])
            imgx_ylist.append(temp_list)
            d = 0
    f.close()
#    image = Image.new("RGB", (256, 256), (0, 0, 0))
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
            draw.line([(i[j-2][0], i[j-2][1]), (i[j-1][0], i[j-1][1]),(i[j][0], i[j][1])], fill=255, width=3)
        # draw.line((i[0], i[1]), fill=(255, 0, 0))
    image.save(result_png)
# def copyPrjTransToTif(resultPath,refPath):
#     refDS = gdal.Open(refPath,0)
#     GeoT = refDS.GetGeoTransform()
#     projection = refDS.GetProjectionRef()
#     del refDS
#
#     # png结果读取
#     rltDS = gdal.Open(resultPath, 1)
#     rltDS.SetGeoTransform(GeoT)
#     rltDS.SetProjection(projection)
#     del rltDS

def read_r_nir_band(rd_f):

    base_ds = gdal.Open(rd_f)
    base_proj = base_ds.GetProjection()
    base_trans = base_ds.GetGeoTransform()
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
    else:
        for i in range(0, bs_num):
            sv_ds.GetRasterBand(i+1).WriteArray(mat[:, :, i])
    sv_ds.FlushCache()
    sv_ds = None
    return path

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

    denom = nir_f + red_f
    valid = np.isfinite(red_f) & np.isfinite(nir_f) & (denom != 0.0)
    ndvi_data = np.full_like(red_f, np.nan)
    ndvi_data[valid] = (nir_f[valid] - red_f[valid]) / denom[valid]
    count = int((~valid).sum())

    save_tif_img(sav_file_full, img_proj, img_trans, ndvi_data)
    print("Finished calculation of NDVI")
    print("The number of abnormal pixels are ", count)
    return sav_file_full


def ndvi_batch_cal(imglist, dir_sav):

    # imgs_dir = os.listdir(dir_in)
    img_num = len(imglist)
    print(img_num, "img files are found in calculation of NDVI")

    num_cal = 0
    for imgs_path in imglist:
        # imgs_path = os.path.join(dir_in, dirs)
        # sav_file = os.path.join(dir_sav, dirs)
        # if not os.path.exists(sav_file):
        #     os.mkdir(sav_file)
        # sub_name = "R10m"
        # sub_path = os.path.join(imgs_path, sub_name)
        # sav_path = os.path.join(sav_file, sub_name)
        # if not os.path.exists(sav_path):
        #     os.mkdir(sav_path)
        # sub_img = os.listdir(sub_path)
        # img_fn = sub_img[0]
        img_fn = os.path.basename(imgs_path)
        img_path = imgs_path
        sav_path = dir_sav
        sav_file_full = ndvi_single_pixel(img_path, sav_path, img_fn)

        num_cal += 1

    print(num_cal, "files finished calculation of NDVI")
    return sav_file_full

def read_single_band(rd_f):

    base_ds = gdal.Open(rd_f)
    base_proj = base_ds.GetProjection()
    base_trans = base_ds.GetGeoTransform()
    mat = base_ds.ReadAsArray()

    return mat, base_proj, base_trans


def veg_cover_single_pixel(ndvi_f, sav_f, f_name):

    print(f_name, 'is being processing')
    ndvi_data, ds_proj, ds_trans = read_single_band(ndvi_f)
    (ds_rows, ds_cols) = ndvi_data.shape
    ndvi_mat = np.array(ndvi_data, dtype=float)

    loc_ind = f_name.find("NDVI")
    base_str = f_name[0:loc_ind]
    t_file = base_str + "veg_coverage.tif"
    sav_path = os.path.join(sav_f, t_file)

    ndvi_mat_filt = ndvi_mat
    nan_mask = np.isnan(ndvi_mat_filt)
    ndvi_mat_filt[nan_mask] = 0.0
    count = int(nan_mask.sum())

    max_v = np.max(ndvi_mat_filt)
    min_v = 0.05
    denom_v = max_v - min_v
    cover_v = np.where(
        denom_v != 0.0,
        np.clip((ndvi_mat_filt - min_v) / denom_v, 0, 1),
        0.0,
    )
    cover_v[nan_mask] = 0.0

    path = save_tif_img(sav_path, ds_proj, ds_trans, cover_v)
    print(t_file, " is calculated")
    return path

def batch_cal_cover(dir_ndvi, dir_sav):

    ndvi_f = os.listdir(dir_ndvi)
    num_f = len(ndvi_f)
    print(num_f, " NDVI files are found in calculation of vegetation coverage")

    for fs in ndvi_f:
        f_path = os.path.join(dir_ndvi, fs)
        sav_path = os.path.join(dir_sav, fs)
        sav_r10 = dir_sav
        # if not os.path.exists(sav_path):
        #     os.mkdir(sav_path)
        #
        # r10_path = os.path.join(f_path, 'R10m')
        # sav_r10 = os.path.join(sav_path, 'R10m')
        # if not os.path.exists(sav_r10):
        #     os.mkdir(sav_r10)
        # sub_f = os.listdir(r10_path)
        # for img in sub_f:
        #     loc = img.find("NDVI")
        #     if loc != -1:
        #         f_name = img
        if fs.find("NDVI")>=0:
            ndvi_path = f_path
            f_name = fs
            savepath = veg_cover_single_pixel(ndvi_path, sav_r10, f_name)

    print(num_f, "file finished calculation")
    return savepath


def bi_img_prepare(inp_dir, sav_dir):

    s2_files = os.listdir(inp_dir)
    num_s2 = len(s2_files)
    print(num_s2, "S2 files are being prepared")
    str_new = []
    for s2_f in s2_files:
        # star_1 = s2_f.find("_20")
        # star_2 = s2_f.find("_20", star_1+1)
        # s2_new = s2_f[0:star_1] + s2_f[star_2-7:star_2-1]
        s2_new = os.path.splitext(s2_f)[0]
        str_new.append(s2_new)

    count = 0
    for num in range(num_s2):
        s2_f_path = os.path.join(inp_dir, s2_files[num])
        sav_path = os.path.join(sav_dir, str_new[num])
        # if not os.path.exists(sav_path):
        #     os.mkdir(sav_path)
        os.makedirs(sav_path,exist_ok=True)
        # s2_f_de = os.path.join(s2_f_path, "R10m")
        # coveg_files = os.listdir(s2_f_de)
        # for coveg_f in coveg_files:
        coveg_path = s2_f_path
        coveg_sav = os.path.join(sav_path, s2_files[num])
        shutil.copy(coveg_path, coveg_sav)
        print(s2_files[num], "is copied")
        count += 1

    print(count, "S2 files are prepared for bi-detect")


def detect_single(read_fd, sav_fd):

    img_files = os.listdir(read_fd)
    img_num = len(img_files)
    if img_num < 2:
        raise ValueError(f"双时相检测需要至少 2 景影像，当前仅提供 {img_num} 景")
    print(img_num, "images are used for detection")

    # img_bs = img_files[0]
    bs_path = os.path.join(read_fd, img_files[0], os.listdir(os.path.join(read_fd, img_files[0]))[0])
    f_1_name = os.path.basename(bs_path)
    bs_data, bs_proj, bs_trans = read_single_band(bs_path)
    (bs_rows, bs_cols) = bs_data.shape
    bs_mat = np.array(bs_data)
    bs_mat_m = np.maximum(bs_mat, 0.000001)

    count = 0
    # for num_u in range(1, img_num):
    det_path = os.path.join(read_fd, img_files[1],os.listdir(os.path.join(read_fd, img_files[1]))[0])
    f_2_name = os.path.basename(det_path)
    det_ds = gdal.Open(det_path)
    det_data = det_ds.ReadAsArray()
    (det_rows, det_cols) = det_data.shape
    det_mat = np.array(det_data)
    det_mat_m = np.maximum(det_mat, 0.000001)
    if bs_cols != det_cols or bs_rows != det_rows:
        raise ValueError(f"双时相影像尺寸不一致: base=({bs_rows},{bs_cols}) detect=({det_rows},{det_cols})")

    dif_mat = det_mat_m - bs_mat_m
    dif_mat_neg = np.minimum(dif_mat, 0)
    dif_mat_neg_m = np.abs(dif_mat_neg)

    # img_bs = img_files[0]
    # nm_bs = f_1_name.find("_veg")
    # cur_name = f_1_name
    # star_1 = f_1_name.find("_20")
    # star_2 = f_2_name.find("_veg")
    base_loc = f_1_name.find("_veg")
    det_loc = f_2_name.find("_veg")
    hd_name = f_1_name[0:base_loc] + f_2_name[det_loc-16:det_loc]
    dif_neg_file = hd_name + "_Neg_diff.tif"
    dif_neg_path = os.path.join(sav_fd, dif_neg_file)

    save_tif_img(dif_neg_path, bs_proj, bs_trans, dif_mat_neg_m)

    count += 1
    print(count, "pairs of bi-temporal images are detected")


def detect_batch(s2_dir, sav_dir):

    img_locs = os.listdir(s2_dir)
    loc_num = len(img_locs)
    print(loc_num, "study sites are found")
    count = 0
    # for loc in img_locs:
        # loc_path = os.path.join(s2_dir, loc)
        # sav_loc = os.path.join(sav_dir, loc)
        # if not os.path.exists(sav_loc):
        #     os.mkdir(sav_loc)
        #
        # print(loc, "is being processed")
    detect_single(s2_dir, sav_dir)
    count += 1
    print(count, "study sites are processed")


def Veg_sel(de_f, mk_f, sv_f):

    de_ds = gdal.Open(de_f)
    de_type = de_ds.GetRasterBand(1).DataType
    de_proj = de_ds.GetProjection()
    de_geo = de_ds.GetGeoTransform()
    cols_de = de_ds.RasterXSize
    rows_de = de_ds.RasterYSize

    mk_ds = gdal.Open(mk_f)
    cols_mk = mk_ds.RasterXSize
    rows_mk = mk_ds.RasterYSize

    if cols_de != cols_mk or rows_de != rows_mk:
        print("The dimension of the two images is inconsistent")
        return

    driver = gdal.GetDriverByName('GTiff')
    sv_ds = driver.Create(sv_f, cols_de, rows_de, 1, de_type)
    sv_ds.SetProjection(de_proj)
    sv_ds.SetGeoTransform(de_geo)

    de_data = de_ds.ReadAsArray()
    mk_data = mk_ds.ReadAsArray()
    de_mat = np.array(de_data)
    mk_mat = np.array(mk_data)

    new_data = de_mat * mk_mat
    sv_ds.GetRasterBand(1).WriteArray(new_data)
    sv_ds.GetRasterBand(1).FlushCache()

    de_ds = None
    mk_bs = None
    sv_ds = None


def Grs_sel(de_f, mk_f, sv_f):

    de_ds = gdal.Open(de_f)
    # mk_f = fr"D:\2023_QY_RS\Code\Python\Aerospace_academy\Process_VGT_DES\outdes.shp"
    res = gdal.Warp(sv_f,
                    de_ds,
                    format='GTiff',
                    cutlineDSName=mk_f,
                    cropToCutline=False,
                    dstNodata=0)
    del res


def batch_sel(de_dr, GrassPath, sv_dir):

    de_files = os.listdir(de_dr)
    file_num = len(de_files)
    print(file_num, 'files are found in the file')

    # mk_imgs = os.listdir(mk_dr)

    # if file_num == 1:
    file_p = os.path.join(de_dr, de_files[0])
    de_imgs = os.listdir(de_dr)
    img_num = len(de_imgs)

    de_file_path = os.path.join(de_dr, de_files[0])

    for n in range(0, img_num):
        fname, ext = os.path.splitext(de_imgs[n])
        sv_f = fname + '_Sel' + ext
        sv_full = os.path.join(sv_dir, sv_f)
        de_img_path = os.path.join(de_dr, de_imgs[n])
        mk_path = GrassPath
        # Veg_sel(de_img_path, mk_path, sv_full)
        Grs_sel(de_img_path, mk_path, sv_full)
        print(de_imgs[n], 'is processed')
    return sv_full
    # print('Processing is finished')


def img_pro(img_f, win_size, sav_f):

    rs_set = gdal.Open(img_f)
    cols = rs_set.RasterXSize
    rows = rs_set.RasterYSize
    pro = rs_set.GetProjection()
    geo = rs_set.GetGeoTransform()

    num_col = int(cols/win_size)
    num_row = int(rows/win_size)
    rem_col = cols % win_size
    rem_row = rows % win_size
    ### 修改测试
    # rem_col = cols
    # rem_row = rows
    col_str = int(rem_col/2)
    row_str = int(rem_row/2)

    rs_data = rs_set.ReadAsArray()
    rs_mat = np.array(rs_data)
    loc_mat = np.zeros((num_row * num_col), dtype=float)

    for row in range(0, num_row):
        for col in range(0, num_col):
            temp_mat = rs_mat[row_str + row * win_size:row_str + (row + 1) * win_size, col_str + col * win_size:col_str + (col + 1) * win_size]
            max_v = np.max(temp_mat)
            loc_mat[row * num_col + col] = max_v

    non_ind = np.nonzero(loc_mat)
    non_mat = loc_mat[non_ind]
    non_num = len(non_mat)
    if non_num == 0:
        mod_mat = np.zeros_like(rs_mat, dtype=np.uint8)
    else:
        loc_sel = max(int(non_num / 20), 0)
        sort_mat = np.sort(non_mat)[::-1]
        sel_v = sort_mat[loc_sel]
        mod_mat = np.where(rs_mat > sel_v, 1, 0)
    if os.path.exists(sav_f):
        os.remove(sav_f)
    save_tif_img(sav_f, pro, geo, mod_mat)
    print(sav_f, "is saved")


def bacth_pro(img_dir, win_s, savetif):

    imgs = os.listdir(img_dir)
    img_num = len(imgs)
    print(img_num, "imgs were found")
    num_p = 0

    # for n in range(0, img_num):
    fname, ext = os.path.splitext(imgs[num_p])
    sv_f = savetif
    sv_full = sv_f
    img_path = os.path.join(img_dir, imgs[num_p])

    img_pro(img_path, win_s, sv_full)

    num_p += 1

    print(num_p, 'imgs are finished')
    return sv_full


## 临时写成tif文件
def write2tif(img_f,sav_f):
    rs_set = gdal.Open(img_f)
    pro = rs_set.GetProjection()
    geo = rs_set.GetGeoTransform()
    rs_data = rs_set.ReadAsArray()
    rs_mat = np.array(rs_data)
    ###
    mod_mat = np.where(np.abs(rs_mat) > 0.1, 1, 0)
    save_tif_img(sav_f, pro, geo, mod_mat)
    print(sav_f, "is saved")


def runtask(data):
    from .creat_shp import create_shp

    docker_path = os.path.dirname(__file__)
    # img_in_tifs = fr"D:/20241126/input_warp/T50TQQ_20190704T025551_R10_warp.tif|D:/20241126/input_warp/T50TQQ_20200708T025551_R10_warp.tif"
    img_in_tifs = data[0]
    imglist = img_in_tifs.split("|")
    result_dir = data[2]
    grass_mask_path = None
    if data[-3] or data[-2]:
        ## 判断是否有参照数据输入
        ### 从数据库中获取对应区域草地掩膜矢量shp
        outshp = os.path.join(result_dir, 'outdes.shp')
        create_shp(data[-3], data[-2], imglist[0], outshp)
        if len(data) > 9 and data[9]:
            from apps.foundation.geo.ref_vector import refine_vector_to_gdf, write_ref_vector
            write_ref_vector(refine_vector_to_gdf(data[9], imglist[0]), imglist[0], outshp)
            print("已用 VLM 精修后的参照矢量面覆写草地掩膜")
        grass_mask_path = outshp
    templist = data[4]
    coord_list = templist
    crs, projection = coordtransform(imglist[0], coord_list)
    print(f"输入影像框{imglist}")
    for file in imglist:
        img_in_path = file
        if not img_in_path.lower().endswith((".tif", ".tiff")):
            continue  # 仅处理栅格，避免矢量误入栅格流程
        try:
            print(f"coord_list:{coord_list}")
            # crs, projection = coordtransform(img_in_path, coord_list)
            imgname = os.path.basename(img_in_path)
            # try:
            shp_path = os.path.join(result_dir, os.path.splitext(imgname)[0] + ".shp")
            print("获取裁剪范围矢量shp")
            create_polygon(coord_list, shp_path, projection)
            out_file = os.path.join(result_dir, os.path.splitext(imgname)[0] + f"_warp{os.path.splitext(imgname)[1]}")
            filePath = img_in_path
            if os.path.splitext(out_file)[1] == ".tif":
                # try:
                #     Warp(filePath, shp_path, out_file)
                # except:
                ### 移除遗留文件
                if os.path.exists(out_file):
                    os.remove(out_file)
                gdal.Warp(out_file, filePath, outputBounds=[coord_list[0], coord_list[1], coord_list[2], coord_list[3]])
                print(f"输入tif{filePath}剪裁成功，结果tif为{out_file}")
            else:
                gdal.Warp(out_file, filePath, cutlineDSName=shp_path, cropToCutline=True)
                print("输入影像shp裁剪成功")
            imglist[imglist.index(img_in_path)] = out_file
        except Exception as e:
            print(f"处理 {img_in_path} 报错: {e} \n"
                  f"ClipBBOX为空，不做剪裁")
    time_Str = datetime.datetime.today().strftime("%Y-%m-%d_%H_%M_%S")
    main_dir = os.path.join(result_dir, f"intermediate_{time_Str}")
    ndvi_sv_dir = fr"{main_dir}/NDVI_files"
    os.makedirs(ndvi_sv_dir, exist_ok=True)
    ndvi_batch_cal(imglist[:2], ndvi_sv_dir)
    veg_dir = fr"{main_dir}/Veg_cover"
    os.makedirs(veg_dir, exist_ok=True)
    batch_cal_cover(ndvi_sv_dir, veg_dir)
    bi_dir = fr"{main_dir}/Pair_imgs"
    os.makedirs(bi_dir, exist_ok=True)
    bi_img_prepare(veg_dir, bi_dir)
    bi_det = fr"{main_dir}/Detect_imgs"
    os.makedirs(bi_det, exist_ok=True)
    detect_batch(bi_dir, bi_det)
    tif_files = getFiles(bi_det, ".tif")
    if not tif_files:
        raise FileNotFoundError(f"在 {bi_det} 中未找到 .tif 文件")
    under_tif = tif_files[0]
    # 复制文件
    copyfilepath = os.path.join(result_dir, os.path.basename(under_tif))
    shutil.copy2(under_tif, copyfilepath)
    dir_sv = data[2]
    os.makedirs(dir_sv, exist_ok=True)
    savetif = os.path.join(dir_sv, data[3][0])
    ##############缺少草地分类数据#################

    if data[-2] and grass_mask_path and len(imglist) == 2:
        print("检测到草地掩膜数据，进行草地覆盖破坏图展示")
        GrassPath = grass_mask_path
        # cov_dir = fr"{main_dir}/Grass_cover"
        # os.makedirs(cov_dir, exist_ok=True)
        des_dir = fr"{main_dir}/Grass_des"
        sz = 15
        os.makedirs(des_dir, exist_ok=True)
        batch_sel(bi_det, GrassPath, des_dir)
        # result_tif = bacth_pro(des_dir, sz, savetif)
        ## 临时修改2025.06.05
        des_files = os.listdir(des_dir)
        if not des_files:
            raise FileNotFoundError(f"草地破坏目录 {des_dir} 为空")
        imgs = os.path.join(des_dir, des_files[0])
        ### 临时处理写入文件
        write2tif(imgs,savetif)
        # shutil.copy2(imgs,savetif)
        result_tif = savetif
        # result_tif = bacth_pro(des_dir, sz, savetif)
    ###############################################
    else:
        os.makedirs(dir_sv, exist_ok=True)
        sz = 15
        result_tif = bacth_pro(bi_det, sz, savetif)
    print("将输出结果投影坐标系转换为4326形式")
    tif_4326 = result_tif.replace(".tif", f"_4326_{uuid.uuid4().hex[:8]}.tif")
    print(fr"[before_rectification]{imglist[0]}")
    print(fr"[under_rectification]{copyfilepath}")
    ##命令行执行
    src_ds = gdal.Open(result_tif)
    if src_ds is None:
        raise RuntimeError(f"GDAL 无法打开源文件用于重投影: {result_tif}")
    src_ds = None
    gdal.Warp(tif_4326, result_tif, dstSRS='EPSG:4326')
    print("[result_tif]" + tif_4326)
    # filelist = [imglist[0],under_tif,tif_4326]
    # main("植被覆盖度","outxlsx",filelist)
    # print()
    png_4326 = tif_4326.replace(".tif", ".png")
    tif_to_png(tif_4326, png_4326)
    print("进行png图片生成")
    print("[result_png]" + png_4326)
    result_json = tif_4326.replace(".tif", ".geojson")
    GridToVector(tif_4326, result_json)
    jsonreside(result_json, dnumber=1)
    print("[result_json]" + result_json)
    print("json数据格式处理已经完成")
    abs_main = os.path.abspath(main_dir)
    abs_result = os.path.abspath(result_dir)
    if not abs_main.startswith(abs_result):
        raise PermissionError(f"安全拒绝: 中间目录 {abs_main} 不在输出目录 {abs_result} 下")
    shutil.rmtree(main_dir)
    return True


##获取数值指标
def calculate_raster_mean(file_path):
    # 打开栅格文件
    ds = gdal.Open(file_path)
    if ds is None:
        raise ValueError(f"无法打开文件: {file_path}")

    # 获取第一个波段
    band = ds.GetRasterBand(1)

    # 读取波段数据到numpy数组
    data = band.ReadAsArray()

    # 计算均值，忽略NoData值
    nodata = band.GetNoDataValue()
    if nodata is not None:
        data = np.ma.masked_equal(data, nodata)

    # 计算均值
    mean_value = np.mean(data)

    # 关闭数据集
    ds = None

    return mean_value

##指标算法
def indextask(data):
    docker_path = os.path.dirname(__file__)
    # img_in_tifs = fr"D:/20241126/input_warp/T50TQQ_20190704T025551_R10_warp.tif|D:/20241126/input_warp/T50TQQ_20200708T025551_R10_warp.tif"
    # img_in_tifs = data[0]
    # imglist = img_in_tifs.split("|")
    imglist = data[0].split("|")
    templist = data[4]
    coord_list = templist
    result_dir = data[2]
    grass_mask_path = None
    if data[-3] or data[-2] or (len(data) > 9 and data[9]):
        ## 判断是否有参照数据输入，生成草地掩膜用于 geojson 标记范围限制
        from .creat_shp import create_shp
        outshp = os.path.join(result_dir, 'outdes.shp')
        create_shp(data[-3], data[-2], imglist[0], outshp)
        if len(data) > 9 and data[9]:
            from apps.foundation.geo.ref_vector import refine_vector_to_gdf, write_ref_vector
            write_ref_vector(refine_vector_to_gdf(data[9], imglist[0]), imglist[0], outshp)
            print("已用 VLM 精修后的参照矢量面覆写草地掩膜")
        grass_mask_path = outshp
    crs, projection = coordtransform(imglist[0], coord_list)
    print(f"输入影像框{imglist}")
    for file in imglist:
        img_in_path = file
        if not img_in_path.lower().endswith((".tif", ".tiff")):
            continue  # 仅处理栅格，避免矢量误入栅格流程
        try:
            print(f"coord_list:{coord_list}")
            # crs, projection = coordtransform(img_in_path, coord_list)
            imgname = os.path.basename(img_in_path)
            # try:
            shp_path = os.path.join(result_dir, os.path.splitext(imgname)[0] + ".shp")
            print("获取裁剪范围矢量shp")
            create_polygon(coord_list, shp_path, projection)
            out_file = os.path.join(result_dir, os.path.splitext(imgname)[0] + f"_warp{os.path.splitext(imgname)[1]}")
            filePath = img_in_path
            if os.path.splitext(out_file)[1] == ".tif":
                # try:
                #     Warp(filePath, shp_path, out_file)
                # except:
                ### 移除遗留文件
                if os.path.exists(out_file):
                    os.remove(out_file)
                gdal.Warp(out_file, filePath, outputBounds=[coord_list[0], coord_list[1], coord_list[2], coord_list[3]])
                print(f"输入tif{filePath}剪裁成功，结果tif为{out_file}")
            else:
                gdal.Warp(out_file, filePath, cutlineDSName=shp_path, cropToCutline=True)
                print("输入影像shp裁剪成功")
            imglist[imglist.index(img_in_path)] = out_file
        except Exception as e:
            print(f"处理 {img_in_path} 报错: {e} \n"
                  f"ClipBBOX为空，不做剪裁")
    time_Str = datetime.datetime.today().strftime("%Y-%m-%d_%H_%M_%S")
    main_dir = os.path.join(result_dir, f"intermediate_{time_Str}")
    ndvi_sv_dir = fr"{main_dir}/NDVI_files"
    os.makedirs(ndvi_sv_dir, exist_ok=True)
    ndvi_batch_cal(imglist[:1], ndvi_sv_dir)
    veg_dir = fr"{main_dir}/Veg_cover"
    os.makedirs(veg_dir, exist_ok=True)
    savepath = batch_cal_cover(ndvi_sv_dir, veg_dir)
    # 将植被覆盖度进行结果拷贝
    # 复制文件
    result_tif = os.path.join(data[2], data[3][0])
    shutil.copy2(savepath, result_tif)
    ##命令行执行
    print("将输出结果投影坐标系转换为4326形式")
    tif_4326 = result_tif.replace(".tif", f"_4326_{uuid.uuid4().hex[:8]}.tif")
    gdal.Warp(tif_4326, result_tif, dstSRS='EPSG:4326')
    print("[result_tif]" + tif_4326)
    png_4326 = tif_4326.replace(".tif", ".png")
    print("进行png图片生成")
    tif_to_png(tif_4326, png_4326, max_dim=1024)
    if not os.path.exists(png_4326):
        raise RuntimeError(f"PNG 生成失败: {png_4326}")
    print("[result_png]" + png_4326)
    if grass_mask_path:
        result_json = tif_4326.replace(".tif", ".geojson")
        degraded_grassland_to_geojson(tif_4326, result_json, mask_path=grass_mask_path, threshold=0.30)
        print("[result_json]" + result_json)
        print("json数据格式处理已经完成")
    meandata = float(calculate_raster_mean(tif_4326))
    logger = logging.getLogger(__name__)
    logger.info("indextask 结果均值: %s", meandata)
    return True



if __name__ == "__main__":
    try:
        #        xmlPath = '/app/CQCCRS/WorkDir/Python/Process_CITY_IC/CD_Project/CITY_IC.xml'#临时处理
        data = parseXmlParam(sys.argv[1])  # sys.argv[1]
        #        data = parseXmlParam(xmlPath)
    except Exception as e:
        print("读取XML配置失败@" + str(e))
        exit(0)
    if len(sys.argv) == 3 and sys.argv[2] == "debug":
        pass
    else:
        # xml 读取路径
        logPath = data[1]
        # 临时处理
        docker_path_2 = os.path.dirname(__file__)
        # logPath = docker_path_2 + '/Veg_des_S2A.log'
        if not os.path.exists(os.path.dirname(logPath)):
            os.makedirs(os.path.dirname(logPath))
        logfile = open(logPath, 'w+')
        sys.stdout = UnicodeStreamFilter(sys.stdout)
    print("开始计算")

    Begin_Time = datetime.datetime.today()
    Work_Status = 2
    try:
        if data[-1] == 'true':
            ##单指标函数
            flag = indextask(data)
        else:
            flag = runtask(data)

    except:
        flag = False
        print("需要输入两张同区域同分辨率的不同时相影像")
    if flag:
        print("SUCCESS")
        Work_Status = 4
    else:
        print("FAIL")
        Work_Status = 3
    End_Time = datetime.datetime.today()
    Use_Time = int((End_Time - Begin_Time).total_seconds())
    ###最终数据入库操作流程
    # datatoRSdb(Begin_Time, End_Time, Use_Time, Work_Status, data[0].split("|")[0], data[1])
