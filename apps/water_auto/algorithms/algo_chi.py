# -*- coding: utf-8 -*-

import datetime
import random
import sys
import time
import os
import subprocess
import shutil
import xml.dom.minidom

import numpy as np
import math
from .Get_Clip import get_Clip
from .Testmerge import mergetotif
import rasterio
import json
from PIL import Image, ImageDraw
from .water import getmasktif, delete_mask
from osgeo import osr, ogr, gdal
import geopandas as gpd
import copy
from .test_chi import taskchi
from .accuracy_verification import accuracy_verification


def get_polygon(tifpath, jsonpath, result_png):
    imgx_ylist = list()
    ds_tif = gdal.Open(tifpath)
    G = ds_tif.GetGeoTransform()
    with open(jsonpath, "r", encoding='utf-8') as f:
        json_str = f.read()
        your_dict = json.loads(json_str, strict=False)
        for j in your_dict['features']:
            temp_list = list()
            for m in j['geometry']['coordinates'][0]:
                x = float(m[0])
                y = float(m[1])
                dv = G[1] * G[5] - G[2] * G[4]
                imgX = (int)((G[5] * x - G[2] * y - G[0] * G[5] + G[3] * G[2]) / dv)
                imgY = (int)(-(G[4] * x - G[1] * y - G[0] * G[4] + G[3] * G[1]) / dv)
                temp_list.append([imgX, imgY])
            imgx_ylist.append(temp_list)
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
    image.save(result_png)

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
    if -180 <= extent[0] <= 180 and -90 <= extent[1] <=90:
        print(f"此时输入数据为wgs84坐标系，无需转换")
        pass
    else:
        for i in range(0, len(coord_list), 2):
            import utm
            x, y = convert_coordinates(coord_list[i+1], coord_list[i], transformer)
            coord_list[i], coord_list[i+1] = x, y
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


def jsonreside(jsonPath, dnumber=0,jsonflag=False):
    with open(jsonPath, "r", encoding='utf-8') as f:
        json_str = f.read()
        your_dict = json.loads(json_str, strict=False)
        features = your_dict['features']
        label = 0
        newfeatures = []
        for i in (features):
            d = i['properties']['Value']
            if dnumber == 0:
                if d > 0:
                    newfeatures.append(i)
            else:
                if d != dnumber:
                    newfeatures.append(i)
        your_dict['features'] = newfeatures
        f.close()
    with open(jsonPath, "w", encoding='utf-8') as w:
        json.dump(your_dict, w)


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


def extract_and_save_tif(input_tif, output_tif):
    dataset = gdal.Open(input_tif, gdal.GA_ReadOnly)
    if dataset is None:
        raise ValueError(f"无法打开输入的tif文件: {input_tif}")

    projection = dataset.GetProjection()
    geotransform = dataset.GetGeoTransform()
    width = dataset.RasterXSize
    height = dataset.RasterYSize
    bands = dataset.RasterCount

    band = dataset.GetRasterBand(1)
    raster_data = band.ReadAsArray()

    extracted_data = np.where(raster_data > 140, 1, 0)

    driver = gdal.GetDriverByName('GTiff')
    output_dataset = driver.Create(output_tif, width, height, bands, gdal.GDT_Float32)
    if output_dataset is None:
        raise ValueError(f"无法创建输出的tif文件: {output_tif}")

    output_dataset.SetProjection(projection)
    output_dataset.SetGeoTransform(geotransform)

    output_band = output_dataset.GetRasterBand(1)
    output_band.WriteArray(extracted_data)
    output_band.FlushCache()

    band = None
    dataset = None
    output_band = None
    output_dataset = None


def parseXmlParam(xmlPath):
    dom = xml.dom.minidom.parse(xmlPath)
    root = dom.documentElement
    inputs = root.getElementsByTagName('InputDataFile')[0].childNodes[0].data
    arrInputs = inputs.split("|")
    outDir = root.getElementsByTagName('OutputDataFilePath')[0].childNodes[0].data
    outName = root.getElementsByTagName('OutputDataFile')[0].getAttribute("value")
    logPath = root.getElementsByTagName('LogInfoFile')[0].childNodes[0].data
    coord_list = list()
    coord_str = ""
    MINPloygon = 500
    task = 'None'
    accuracytype = 'None'
    for i in root.getElementsByTagName('InversionArg'):
        if i.getAttribute("name") == "ClipBBOX":
            try:
                coord_str = i.getAttribute("value")
                maxlon = float(coord_str.split(",")[2])
                maxlat = float(coord_str.split(",")[3])
                minlon = float(coord_str.split(",")[0])
                minlat = float(coord_str.split(",")[1])
                coord_list = [minlon, minlat, maxlon, maxlat]
            except:
                print("剪裁数据为空，不做特定的剪裁要求")
        if i.getAttribute("name") == 'MINPloygon':
            try:
                MINPloygon = int(i.getAttribute("value"))
                print(f"耕地面积获取成功，修改为{MINPloygon}")
            except:
                print("最小耕地面积获取失败")
        if i.getAttribute("name") == 'Task':
            try:
                task = i.getAttribute("value")
            except:
                print("剪裁数据为空，不做特定的剪裁要求")
        if i.getAttribute("name") == 'accuracytype':
            print("测试是否加入判断")
            try:
                accuracytype = i.getAttribute("value")
            except:
                print(fr"输入特定精度验证的区域掩膜{accuracytype}")

    print("获取coord_list成功")

    redBandNo = 0
    nirBandNo = 0

    return (inputs, redBandNo, nirBandNo, outDir, outName, logPath, coord_list, MINPloygon, task, accuracytype)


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


def TifToPng(tifPath,pngPath):
    raster = gdal.Open(tifPath)
    if raster == None :
        return
    nXSize = raster.RasterXSize
    nYSize = raster.RasterYSize
    geotransform = raster.GetGeoTransform()
    band = raster.GetRasterBand(1)

    ndvi_array = band.ReadAsArray()
    ndvi_array = np.asarray(ndvi_array)

    color_list = [
        (223,216,206,255),
        (200,191,175,255),
        (174,147,102,255),
        (177,150,120,255),
        (175,147,102,255),
        (165,194,86,255),
        (147,184,20,255),
        (111,142,26,255),
        (117,166,0,255),
        (106,160,3,255),
        (72,141,4,255),
        (72,141,12,255),
        (17,98,0,255),
        (1,73,1,255),
        (2,41,2,255)
    ]


    red_array = np.zeros( (nYSize,nXSize) )
    green_array = np.zeros(( nYSize,nXSize ))
    blue_array = np.zeros( (nYSize,nXSize))
    alpha_array = np.zeros( (nYSize,nXSize ))

    for x in range(0,nXSize):
        for y in range(0,nYSize):
            try:
                index = int( math.floor( ndvi_array[y][x]*15 ) )
                index = min(index,14)
                index = max(index,0)
                color = color_list[ index ]
                red_array[y][x] = color[0]
                green_array[y][x] =  color[1]
                blue_array[y][x] =  color[2]
                alpha_array[y][x] =  color[3]
            except:
                pass

    if os.path.exists(pngPath):
        os.remove(pngPath)
    driver = gdal.GetDriverByName('BMP')
    outRaster = driver.Create(pngPath, nXSize, nYSize , 3, gdal.GDT_Byte,options=["COMPRESS=JPEG"])

    outband = outRaster.GetRasterBand(1)
    outband.SetNoDataValue(255)
    outband.WriteArray(red_array)

    outband = outRaster.GetRasterBand(2)
    outband.SetNoDataValue(255)
    outband.WriteArray(green_array)

    outband = outRaster.GetRasterBand(3)
    outband.SetNoDataValue(255)
    outband.WriteArray(blue_array)

    outband.FlushCache()
    del outRaster
    pass


def copyPrjTransToTif(resultPath,refPath):
    refDS = gdal.Open(refPath,0)
    GeoT = refDS.GetGeoTransform()
    projection = refDS.GetProjectionRef()
    del refDS

    rltDS = gdal.Open(resultPath, 1)
    rltDS.SetGeoTransform(GeoT)
    rltDS.SetProjection(projection)
    del rltDS


def maketif(inputimg,outtifimg):
    raster = gdal.Open(inputimg)
    boduancount = raster.RasterCount
    nXSize = raster.RasterXSize
    nYSize = raster.RasterYSize
    geotransform = raster.GetGeoTransform()
    print(boduancount)
    if boduancount > 3:
        bandRed = raster.GetRasterBand(1)
        bandNir = raster.GetRasterBand(4)
    else:
        bandRed = raster.GetRasterBand(1)
        bandNir = raster.GetRasterBand(4)
    print(bandNir)
    projection = raster.GetProjectionRef()

    pix_arrayRed = bandRed.ReadAsArray()
    pix_arrayRed = np.asarray(pix_arrayRed)
    pix_arrayNir = bandNir.ReadAsArray()
    pix_arrayNir = np.asarray(pix_arrayNir)

    print("栅格计算")
    if boduancount > 3:
        print("发现红外波段进行归一化处理")
        tepix_array = -2913.8 * (pix_arrayRed - pix_arrayNir) + 58.962
    else:
        print("无需处理")
        tepix_array = -2913.8 * (pix_arrayRed - pix_arrayNir) + 58.962
    pix_array = np.where(tepix_array < 1, 1, tepix_array)
    pix_array = np.where(pix_array > 150, 150, pix_array)
    print("结束")
    del raster

    driver = gdal.GetDriverByName('GTiff')
    outRaster = driver.Create(outtifimg, nXSize, nYSize, 1, gdal.GDT_Float32)
    outRaster.SetGeoTransform(geotransform)
    outRaster.GetRasterBand(1).WriteArray(pix_array)
    outRaster.SetProjection(projection)
    del outRaster
    return outtifimg


def raster_to_vector(raster_file):
    raster_ds = gdal.Open(raster_file)
    if raster_ds is None:
        print(f"无法打开栅格文件 {raster_file}")
        return

    band = raster_ds.GetRasterBand(1)

    shp_file = raster_file.replace('.tif', '_vec.shp')
    driver = ogr.GetDriverByName('ESRI Shapefile')
    if os.path.exists(shp_file):
        driver.DeleteDataSource(shp_file)

    vector_ds = driver.CreateDataSource(shp_file)
    srs = osr.SpatialReference()
    srs.ImportFromWkt(raster_ds.GetProjection())

    layer = vector_ds.CreateLayer(shp_file[:-4], srs, ogr.wkbPolygon)
    field = ogr.FieldDefn('DN', ogr.OFTInteger)
    layer.CreateField(field)

    gdal.Polygonize(band, None, layer, 0, [], callback=None)

    extract_vec = extract_negative_one_features(layer, shp_file)

    raster_ds = None
    vector_ds = None

    print(f"栅格文件已成功转换为矢量文件 {shp_file}")
    return extract_vec

def remove_small_polygons(shp_file, min_area,result_shp):
    driver = ogr.GetDriverByName('ESRI Shapefile')

    if os.path.exists(result_shp):
        driver.DeleteDataSource(result_shp)

    vector_ds = driver.CreateDataSource(result_shp)
    srs = None

    ds = ogr.Open(shp_file, 0)
    if ds is None:
        print(f"无法打开矢量文件 {shp_file}")
        return

    layer = ds.GetLayer()
    srs = layer.GetSpatialRef()

    out_layer = vector_ds.CreateLayer(result_shp[:-4], srs, ogr.wkbPolygon)

    layer_defn = layer.GetLayerDefn()
    for i in range(layer_defn.GetFieldCount()):
        field_defn = layer_defn.GetFieldDefn(i)
        out_layer.CreateField(field_defn)

    for feature in layer:
        geometry = feature.GetGeometryRef()
        area = geometry.GetArea()
        if area >= min_area:
            out_feature = ogr.Feature(out_layer.GetLayerDefn())
            out_feature.SetGeometry(geometry.Clone())
            for i in range(layer_defn.GetFieldCount()):
                out_feature.SetField(layer_defn.GetFieldDefn(i).GetNameRef(), feature.GetField(i))
            out_layer.CreateFeature(out_feature)

    vector_ds = None
    ds = None

    print(f"面积大于 {min_area} 平方米的多边形已输出到 {result_shp}")
    return result_shp


def extract_negative_one_features(layer, shp_file):
    negative_one_shp = shp_file.replace('.shp', '_negative_one.shp')
    print(f"此时的shp名称为{negative_one_shp}")
    driver = ogr.GetDriverByName('ESRI Shapefile')

    if os.path.exists(negative_one_shp):
        driver.DeleteDataSource(negative_one_shp)

    source_srs = layer.GetSpatialRef()
    target_srs = osr.SpatialReference()
    target_srs.ImportFromEPSG(32649)
    target_srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    source_srs_std = osr.SpatialReference()
    source_srs_std.ImportFromWkt(source_srs.ExportToWkt())
    source_srs_std.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)

    if source_srs != target_srs:
        coord_transform = osr.CoordinateTransformation(source_srs_std, target_srs)
    else:
        coord_transform = None

    vector_ds = driver.CreateDataSource(negative_one_shp)

    out_layer = vector_ds.CreateLayer('negative_one', target_srs, ogr.wkbPolygon)

    layer_defn = layer.GetLayerDefn()
    for i in range(layer_defn.GetFieldCount()):
        field_defn = layer_defn.GetFieldDefn(i)
        out_layer.CreateField(field_defn)

    for feature in layer:
        if feature.GetField('DN') == 1:
            geom = feature.GetGeometryRef().Clone()

            if coord_transform is not None:
                geom.Transform(coord_transform)

            out_feature = ogr.Feature(out_layer.GetLayerDefn())
            out_feature.SetGeometry(geom)
            out_feature.SetField('DN', feature.GetField('DN'))
            out_layer.CreateFeature(out_feature)
            out_feature = None

    vector_ds = None
    print(f"已提取属性值为 -1 的矢量要素到 {negative_one_shp}")
    return negative_one_shp


def getttifimg(inputimg, outimgpath, out_dir):
    raster = gdal.Open(inputimg)
    print("读取数据")
    XSize = raster.RasterXSize
    YSize = raster.RasterYSize
    countsize = XSize *YSize
    print("输入数据为大数据文件，将数据进行剪裁成 256*256 分析")
    current_path = os.getcwd()
    ticks = f'{datetime.datetime.today().day}_{datetime.datetime.today().hour}_{datetime.datetime.today().minute}'
    temp_dir = os.path.join(current_path, f'{ticks}_CHI_Test')
    if not os.path.exists(temp_dir):
        os.makedirs(temp_dir)
    i_len, j_len = get_Clip(inputimg, temp_dir)
    base_dir = os.listdir(temp_dir)
    print(fr"已经完成裁剪，裁剪为{i_len}行{j_len}列")
    water_dir = os.path.join(current_path, f'{ticks}_CHI_water')
    if not os.path.exists(water_dir):
        os.makedirs(water_dir)
    for i in base_dir:
        inputimg = os.path.join(temp_dir, i)
        outputimg = os.path.join(water_dir, i)
        maketif(inputimg, outputimg)
    outtifpath = mergetotif(outimgpath, water_dir, i_len, j_len)
    print("融合图片获取成功")
    shutil.rmtree(temp_dir, ignore_errors=True)
    shutil.rmtree(water_dir, ignore_errors=True)
    return outtifpath



def shp2json(shp_file_path,outjson):
    for enc in ('utf-8', 'gbk', 'gb2312'):
        try:
            gdf = gpd.read_file(shp_file_path, encoding=enc)
            break
        except (UnicodeDecodeError, UnicodeError):
            continue
    else:
        gdf = gpd.read_file(shp_file_path)
    geojson_str = gdf.to_json()
    geojson_dict = json.loads(geojson_str)
    with open(outjson, 'w') as f:
        json.dump(geojson_dict, f)


def tif_to_png(input_path, output_path):
    try:
        image = Image.open(input_path)
        image.save(output_path, "PNG")
        print(f"成功将 {input_path} 转换为 {output_path}")
    except Exception as e:
        print(f"转换失败: {e}")


def jdtask(arrInputs,accuracy_type,outDir,outName,coord_list):
    print("读取数据")
    print(f"coord_list:{coord_list}")
    print(accuracy_type)
    data_root = os.environ.get("WATER_AUTO_ACCURACY_DATA_DIR", "/mnt/srcdata")
    paths_map = {
        "wlsh": {
            "water": f"{data_root}/课题二测试数据/水生态破坏/精度验证/02-neimenggu-wuliangsuhai20231018/waterbody.tif",
            "ayxs": f"{data_root}/Water_AUTO/wlsh/ayfx/ayxs_32649.shp",
            "zsz": f"{data_root}/Water_AUTO/wlsh/zsz/neimenggu_huangzao_truth.shp",
            "width": 3,
        },
        "hzth": {
            "water": f"{data_root}/课题二测试数据/水生态破坏/精度验证/01-huzhou-taihu20231030/waterbody_20231030.tif",
            "ayxs": f"{data_root}/model_data/Water_Auto/jdyz/hzth/ayfx/hzth.shp",
            "zsz": f"{data_root}/model_data/Water_Auto/jdyz/hzth/zsz/huzhou-taihu_algea_truth.shp",
            "width": 3,
        },
        "hbtsnh": {
            "water": f"{data_root}/课题二测试数据/水生态破坏/精度验证/05-河北唐山南湖/nanhu_waterbody_tif.tif",
            "ayxs": f"{data_root}/model_data/Water_Auto/jdyz/hbtsnh/ayfx/tangshan_nanhu_7clues.shp",
            "zsz": f"{data_root}/model_data/Water_Auto/jdyz/hbtsnh/zsz/tangshan_nanhu_algea_truth.shp",
            "width": 1,
        },
        "03th": {
            "water": f"{data_root}/课题二测试数据/水生态破坏/精度验证/03-taihu20240823/waterbody_202400823.tif",
            "ayxs": f"{data_root}/model_data/Water_Auto/jdyz/03taihu/ayfx/03taihu.shp",
            "zsz": f"{data_root}/model_data/Water_Auto/jdyz/03taihu/zsz/taihu_algea_truth.shp",
            "width": 3,
        },
        "jilin": {
            "water": f"{data_root}/课题二测试数据/水生态破坏/精度验证/jilinsonghuahu/waterbody.tif",
            "ayxs": f"{data_root}/model_data/Water_Auto/jdyz/jilin/ayfx/jilin.shp",
            "zsz": f"{data_root}/model_data/Water_Auto/jdyz/jilin/zsz/jilin_songhuahu_algea_truth.shp",
            "width": 3,
        },
        "tjjhh": {
            "water": f"{data_root}/课题二测试数据/水生态破坏/精度验证/tianjingjinhaihu/tianjin_jinhaihu_waterbody.tif",
            "ayxs": f"{data_root}/model_data/Water_Auto/jdyz/tjjhh/ayfx/tjjhh.shp",
            "zsz": f"{data_root}/model_data/Water_Auto/jdyz/tjjhh/zsz/tianjin_jinhaihu-algea.shp",
            "width": 1,
        },
    }
    p = paths_map.get(accuracy_type)
    if p is None:
        raise ValueError(f"Unknown accuracy_type: {accuracy_type}")
    waterpath = p["water"]
    asxspath = p["ayxs"]
    zszpath = p["zsz"]
    widthdata = p["width"]
    inpulist = [arrInputs, waterpath, asxspath, zszpath]
    crs, projection = coordtransform(arrInputs, coord_list)
    result_dir = outDir
    os.makedirs(result_dir, exist_ok=True)
    for file in inpulist:
        print(f"coord_list:{coord_list}")
        img_in_path = file
        imgname = img_in_path.split("/")[-1]
        try:
            shp_path = os.path.join(result_dir, os.path.basename(imgname).replace(".tif",".shp"))
            print("获取裁剪范围矢量shp")
            create_polygon(coord_list, shp_path, projection)
            out_file = os.path.join(result_dir, os.path.basename(imgname).replace(".tif","_warp.tif"))
            filePath = img_in_path
            if os.path.splitext(out_file)[1].find(".tif") >= 0:
                try:
                    os.remove(out_file)
                except:
                    pass
                if gdal.Warp(out_file, filePath, format="GTiff", outputBounds=coord_list) is None:
                    raise RuntimeError("gdalwarp 裁剪失败")
                print(f"输入tif{img_in_path}剪裁成功，结果tif为{out_file}")
            else:
                if gdal.VectorTranslate(out_file, filePath, format="ESRI Shapefile", clipSrc=shp_path) is None:
                    raise RuntimeError("ogr2ogr 裁剪失败")
                print("输入影像shp裁剪成功")
            inpulist[inpulist.index(img_in_path)] = out_file
        except Exception as e:
            print(f"报错原因{e} \n"
                  f"ClipBBOX为空，不做剪裁")
    newRasterfn = os.path.join(outDir, outName)
    reslist = accuracy_verification(inpulist[0], inpulist[3], inpulist[2], inpulist[1], newRasterfn, widthdata)
    for res in reslist:
        res_4236 = res.replace(".tif", "_4326.tif")
        if gdal.Warp(res_4236, res, format="GTiff", dstSRS="EPSG:4326") is None:
            raise RuntimeError("gdalwarp 重投影失败")
        print("[result_tif]" + res_4236)


def runtask(arrInputs,outDir,outName,coord_list,province=None,name=None,red_band=1,nir_band=2,
            refine_vector=None):
    print("读取数据")
    print(f"coord_list:{coord_list}")
    inpulist = [arrInputs]
    crs, projection = coordtransform(arrInputs, coord_list)
    result_dir = outDir
    os.makedirs(result_dir, exist_ok=True)
    for file in inpulist:
        print(f"coord_list:{coord_list}")
        img_in_path = file
        imgname = img_in_path.split("/")[-1]
        try:
            shp_path = os.path.join(result_dir, os.path.basename(imgname).replace(".tif",".shp"))
            print("获取裁剪范围矢量shp")
            create_polygon(coord_list, shp_path, projection)
            out_file = os.path.join(result_dir, os.path.basename(imgname).replace(".tif","_warp.tif"))
            filePath = img_in_path
            if os.path.splitext(out_file)[1].find(".tif") >= 0:
                try:
                    os.remove(out_file)
                except:
                    pass
                if gdal.Warp(out_file, filePath, format="GTiff", outputBounds=coord_list) is None:
                    raise RuntimeError("gdalwarp 裁剪失败")
                print(f"输入tif{img_in_path}剪裁成功，结果tif为{out_file}")
            else:
                if gdal.VectorTranslate(out_file, filePath, format="ESRI Shapefile", clipSrc=shp_path) is None:
                    raise RuntimeError("ogr2ogr 裁剪失败")
                print("输入影像shp裁剪成功")
            inpulist[inpulist.index(img_in_path)] = out_file
        except Exception as e:
            print(f"报错原因{e} \n"
                  f"ClipBBOX为空，不做剪裁")
    # 水体掩膜改从 spatial 库参照矢量提取（不再依赖 WATER_AUTO_WATERBODY_PATH 文件）；
    # 任务带 VLM 精修面（refine_vector）时用精修面栅格化覆写
    from .pg_ref import WATER_MASK_MODEL_TYPE, rasterize_mask_to_tif
    mask_tif = os.path.join(result_dir, "water_mask_from_pg.tif")
    if refine_vector:
        from .pg_ref import rasterize_refine_vector
        rasterize_refine_vector(refine_vector, inpulist[0], mask_tif)
        print("已用 VLM 精修后的参照矢量面栅格化覆写水体掩膜")
    else:
        rasterize_mask_to_tif(inpulist[0], mask_tif, WATER_MASK_MODEL_TYPE, province, name)
    inpulist.append(mask_tif)
    newRasterfn = os.path.join(outDir, outName)
    taskchi(inpulist[0], inpulist[1], newRasterfn, red_band, nir_band)
    print("[result_tif]" + newRasterfn)


def runNDVI(arrInputs, redBandNo, nirBandNo,outDir,outName,coord_list, MINPloygon, task):
    print("读取数据")
    print(f"coord_list:{coord_list}")
    crs, projection = coordtransform(arrInputs, coord_list)
    try:
        shp_path = os.path.join(outDir, outName.replace(".tif", ".shp"))
        print("获取裁剪范围矢量shp")
        create_polygon(coord_list, shp_path, projection)
        out_file = os.path.join(outDir, outName.replace(".tif", "_warp.tif"))
        Warp(arrInputs, shp_path, out_file)
        print("输入tif剪裁成功")
        arrInputs = out_file
    except:
        print("ClipBBOX为空，不做剪裁")
    img = gdal.Open(arrInputs)
    XSize = img.RasterXSize
    YSize = img.RasterYSize
    countsize = XSize * YSize
    print(countsize)
    print("进行NDWI水体掩膜提取")
    masktif = os.path.join(outDir,"mask_ndwi.tif")
    getmasktif(arrInputs, masktif)
    newRasterfn = os.path.join(outDir, outName)
    if countsize >=1000000:
        newRasterfn = getttifimg(arrInputs, newRasterfn, outDir)
    else:
        newRasterfn = maketif(arrInputs, newRasterfn)
    print("将计算结果剔除水体掩膜")
    delete_mask(newRasterfn, masktif)
    print("计算完成")
    print("将输出结果投影坐标系转换为4326形式")
    tif_4326 = newRasterfn.replace(".tif", "_4326.tif")
    outtif = tif_4326.replace(".tif","_temp.tif")
    if gdal.Warp(tif_4326, newRasterfn, format="GTiff", dstSRS="EPSG:4326") is None:
        raise RuntimeError("gdalwarp 重投影失败")
    extract_and_save_tif(newRasterfn, outtif)
    negative_one_shp = raster_to_vector(outtif)
    result_shp = negative_one_shp.replace(".shp", "_out.shp")
    result_shp = remove_small_polygons(negative_one_shp, MINPloygon, result_shp)
    outshp = tif_4326.replace(".tif", ".shp")
    if gdal.VectorTranslate(outshp, result_shp, format="ESRI Shapefile", dstSRS="EPSG:4326") is None:
        raise RuntimeError("ogr2ogr 重投影失败")
    print("shp矢量转为json")
    result_json = outshp.replace(".shp", ".geojson")
    try:
        os.remove(result_json)
    except:
        pass
    shp2json(outshp, result_json)
    print("[result_json]" + result_json)
    print("json数据格式处理已经完成")
    print("[result_tif]" + tif_4326)
    png_4326 = tif_4326.replace(".tif", ".png")
    tif_to_png(tif_4326, png_4326)
    print("[result_png]" + png_4326)
    try:
        os.remove(outtif)
    except:
        pass


def compute(input_tif, output_dir, output_name, **kwargs):
    coord_list = kwargs.get("coord_list", [])
    province = kwargs.get("province", "") or ""
    name = kwargs.get("name", "") or ""
    red_band = kwargs.get("red_band", 1)
    nir_band = kwargs.get("nir_band", 2)
    refine_vector = kwargs.get("refine_vector", "") or ""
    runtask(input_tif, output_dir, output_name, coord_list, province=province, name=name,
            red_band=red_band, nir_band=nir_band, refine_vector=refine_vector)
    result_tif = os.path.join(output_dir, output_name)
    result_png = result_tif.replace(".tif", ".png") if result_tif.endswith(".tif") else result_tif + ".png"
    return {"tif": result_tif, "png": result_png}
