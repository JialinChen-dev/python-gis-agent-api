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
try:
    from .Testmerge import mergetotif
except ImportError:
    mergetotif = None

from osgeo import osr
from osgeo import ogr
from osgeo import gdal


def create_polygon(coord_list, shp_path):
    driver = ogr.GetDriverByName("ESRI Shapefile")
    data_source = driver.CreateDataSource(shp_path)
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(4326)
    layer = data_source.CreateLayer("Polygon", srs, ogr.wkbPolygon)
    field_name = ogr.FieldDefn("Name", ogr.OFTString)
    field_name.SetWidth(20)
    layer.CreateField(field_name)
    field_length = ogr.FieldDefn("Area", ogr.OFTReal)
    layer.CreateField(field_length)
    feature = ogr.Feature(layer.GetLayerDefn())
    feature.SetField("Name", "polygon")
    feature.SetField("Area", "500")
    wkt = f"POLYGON(({coord_list[0][0]} {coord_list[0][1]}, {coord_list[1][0]} {coord_list[1][1]}, {coord_list[2][0]} {coord_list[2][1]}, {coord_list[3][0]} {coord_list[3][1]},{coord_list[0][0]} {coord_list[0][1]}))"
    polygon = ogr.CreateGeometryFromWkt(wkt)
    feature.SetGeometry(polygon)
    layer.CreateFeature(feature)
    feature = None
    data_source = None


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
    for i in root.getElementsByTagName('InversionArg'):
        if i.getAttribute("name") == "ClipBBOX":
            try:
                coord_str = i.getAttribute("value")
                maxlon = float(coord_str.split(",")[2])
                maxlat = float(coord_str.split(",")[3])
                minlon = float(coord_str.split(",")[0])
                minlat = float(coord_str.split(",")[1])
                coord_list = [(maxlon, maxlat), (maxlon, minlat), (minlon, minlat), (minlon, maxlat)]
            except:
                print("剪裁数据为空，不做特定的剪裁要求")
    print("获取coord_list成功")

    redBandNo = 0
    nirBandNo = 0

    return (inputs, redBandNo, nirBandNo, outDir, outName, logPath, coord_list)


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


def maketif(inputimg, waterimg,vegetationimg,outtifimg):
    raster = gdal.Open(inputimg)
    boduancount = raster.RasterCount
    nXSize = raster.RasterXSize
    nYSize = raster.RasterYSize
    geotransform = raster.GetGeoTransform()
    print(boduancount)
    if boduancount>3:
        bandRed = raster.GetRasterBand(1)
        bandNRed = raster.GetRasterBand(4)
        pix_arrayNRed = bandNRed.ReadAsArray()
        pix_arrayNRed = np.asarray(pix_arrayNRed)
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
        pix_array = -2913.8 * (pix_arrayRed - pix_arrayNir) + 58.962
    else:
        print("无需处理")
        pix_array = -2913.8 * (pix_arrayRed - pix_arrayNir) + 58.962
    water = gdal.Open(waterimg)
    if water is None:
        raise RuntimeError(
            f"无法打开黄藻水体掩膜文件: {waterimg}。"
            "请通过 huang_water_tif 参数提供有效路径"
        )
    waterbandRed = water.GetRasterBand(1)
    waterarray = waterbandRed.ReadAsArray()
    de_vegetation = gdal.Open(vegetationimg)
    if de_vegetation is None:
        raise RuntimeError(
            f"无法打开黄藻植被掩膜文件: {vegetationimg}。"
            "请通过 huang_vegetation_tif 参数提供有效路径"
        )
    vegetationbandRed = de_vegetation.GetRasterBand(1)
    vegetatarray = vegetationbandRed.ReadAsArray()
    pix_array = pix_array * waterarray * vegetatarray
    print("结束")
    del raster

    driver = gdal.GetDriverByName('GTiff')
    outRaster = driver.Create(outtifimg, nXSize, nYSize, 1, gdal.GDT_Float32)
    outRaster.SetGeoTransform(geotransform)
    outRaster.GetRasterBand(1).WriteArray(pix_array)
    outRaster.SetProjection(projection)
    del outRaster
    return outtifimg


def getttifimg(inputimg,waterimg,vegetationimg,outimgpath,out_dir):
    raster = gdal.Open(inputimg)
    print("读取数据")
    XSize = raster.RasterXSize
    YSize = raster.RasterYSize
    countsize = XSize *YSize
    print("输入数据为大数据文件，将数据进行剪裁成 256*256 分析")
    current_path = os.getcwd()
    current_dir = current_path + f'/{datetime.datetime.today().day}_{datetime.datetime.today().hour}_{datetime.datetime.today().minute}_MAIN_Test'
    if not os.path.exists(current_dir):
        os.makedirs(current_dir)
    i_len, j_len = get_Clip(inputimg, current_dir)

    water_dir = current_path + f'/{datetime.datetime.today().day}_{datetime.datetime.today().hour}_{datetime.datetime.today().minute}_water_Test'
    if not os.path.exists(water_dir):
        os.makedirs(water_dir)
    get_Clip(waterimg, water_dir)

    vegetation_dir = current_path + f'/{datetime.datetime.today().day}_{datetime.datetime.today().hour}_{datetime.datetime.today().minute}_vegetation_Test'
    if not os.path.exists(vegetation_dir):
        os.makedirs(vegetation_dir)
    get_Clip(vegetationimg, vegetation_dir)
    base_dir = os.listdir(current_dir)
    print(fr"已经完成裁剪，裁剪为{i_len}行{j_len}列")
    out_dir = current_path + f'/{datetime.datetime.today().day}_{datetime.datetime.today().hour}_{datetime.datetime.today().minute}_CHI_water'
    if not os.path.exists(out_dir):
        os.makedirs(out_dir)
    for i in base_dir:
        inputimg = os.path.join(current_dir, i)
        waterimg = os.path.join(water_dir, i)
        vegetationimg = os.path.join(vegetation_dir, i)
        outputimg = os.path.join(out_dir, i)
        maketif(inputimg, waterimg, vegetationimg, outputimg)
    outtifpath = mergetotif(outimgpath, out_dir, i_len, j_len)
    print("融合图片获取成功")
    shutil.rmtree(current_dir, ignore_errors=True)
    shutil.rmtree(out_dir, ignore_errors=True)
    shutil.rmtree(water_dir, ignore_errors=True)
    shutil.rmtree(vegetation_dir, ignore_errors=True)
    return outtifpath


def Getcaijian(Inputs,outDir,outName, coord_list):
    try:
        shp_path = os.path.join(outDir, outName.replace(".tif", ".shp"))
        print("获取裁剪范围矢量shp")
        create_polygon(coord_list, shp_path)
        out_file = os.path.join(outDir, outName.replace(".tif", "_warp.tif"))
        Warp(Inputs, shp_path, out_file)
        print(fr"输入tif：{Inputs}剪裁成功")
        Inputfile = out_file
    except:
        print(fr"{Inputs}:ClipBBOX为空，不做剪裁")
        Inputfile = Inputs
    return Inputfile


def runNDVI(arrInputs, waterimg,vegetationimg,outDir,outName,coord_list):
    print("读取数据")
    print(f"coord_list:{coord_list}")
    for label, param, path in (
        ("水体掩膜", "huang_water_tif", waterimg),
        ("植被掩膜", "huang_vegetation_tif", vegetationimg),
    ):
        if not os.path.exists(path):
            raise FileNotFoundError(
                f"黄藻检测缺少{label}文件: {path}。请通过 {param} 参数提供有效路径"
            )
    if not os.path.exists(outDir):
        os.makedirs(outDir)
    arrInputs = Getcaijian(arrInputs, outDir, outName, coord_list)
    waterName = os.path.basename(waterimg)
    waterimg = Getcaijian(waterimg, outDir, waterName, coord_list)
    vegetationName = os.path.basename(vegetationimg)
    vegetationimg = Getcaijian(vegetationimg, outDir, vegetationName, coord_list)
    img = gdal.Open(arrInputs)
    XSize = img.RasterXSize
    YSize = img.RasterYSize
    countsize = XSize * YSize
    print(countsize)
    newRasterfn = os.path.join(outDir, outName)
    if countsize >=500000:
        newRasterfn = getttifimg(arrInputs, waterimg, vegetationimg, newRasterfn, outDir)
    else:
        newRasterfn = maketif(arrInputs, waterimg, vegetationimg, newRasterfn)
    print("计算完成")
    print("[result_tif]" + newRasterfn)


def compute(input_tif, output_dir, output_name, **kwargs):
    coord_list = kwargs.get("coord_list", [])
    huang_water_tif = kwargs.get("huang_water_tif", "")
    huang_vegetation_tif = kwargs.get("huang_vegetation_tif", "")
    if not huang_water_tif:
        huang_water_tif = os.path.join(os.path.dirname(input_tif), "water.tif")
    if not huang_vegetation_tif:
        huang_vegetation_tif = os.path.join(os.path.dirname(input_tif), "de_vegetation.tif")
    runNDVI(input_tif, huang_water_tif, huang_vegetation_tif, output_dir, output_name, coord_list)
    result_tif = os.path.join(output_dir, output_name)
    result_png = result_tif.replace(".tif", ".png") if result_tif.endswith(".tif") else result_tif + ".png"
    return {"tif": result_tif, "png": result_png}
