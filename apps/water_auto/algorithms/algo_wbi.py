# -*- coding: utf-8 -*-

import datetime
import random
import sys
import time
import os
import subprocess
import xml.dom.minidom

import numpy as np
import math
from .Get_Clip import get_Clip
from .Testmerge import mergetotif
import rasterio
from .water import getmasktif, delete_mask
from .test_shuihua import test_shuihua
from .loadshape import get_srcpolygon
from PIL import Image, ImageDraw
from osgeo import osr, ogr, gdal
import json
import shutil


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
    task = 'None'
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
        if i.getAttribute("name") == 'Task':
            try:
                task = i.getAttribute("value")
            except:
                print("剪裁数据为空，不做特定的剪裁要求")
    print("获取coord_list成功")

    redBandNo = 0
    nirBandNo = 0

    return (inputs, redBandNo, nirBandNo, outDir, outName, logPath, coord_list, task)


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
    tepix_array = -2913.8 * (pix_arrayRed - pix_arrayNir) + 58.962
    pix_array = np.where(tepix_array <= 1, 1, tepix_array)
    pix_array = np.where(pix_array >=150, 150, pix_array)
    print("结束")
    del raster

    driver = gdal.GetDriverByName('GTiff')
    outRaster = driver.Create(outtifimg, nXSize, nYSize, 1, gdal.GDT_Float32)
    outRaster.SetGeoTransform(geotransform)
    outRaster.GetRasterBand(1).WriteArray(pix_array)
    outRaster.SetProjection(projection)
    del outRaster
    return outtifimg


def getttifimg(inputimg, outimgpath, out_dir):
    raster = gdal.Open(inputimg)
    print("读取数据")
    XSize = raster.RasterXSize
    YSize = raster.RasterYSize
    countsize = XSize *YSize
    print("输入数据为大数据文件，将数据进行剪裁成 256*256 分析")
    current_path = os.getcwd()
    ticks = f'{datetime.datetime.today().day}_{datetime.datetime.today().hour}_{datetime.datetime.today().minute}'
    temp_dir = os.path.join(current_path, f'{ticks}_WBI_Test')
    if not os.path.exists(temp_dir):
        os.makedirs(temp_dir)
    i_len, j_len = get_Clip(inputimg, temp_dir)
    base_dir = os.listdir(temp_dir)
    print(fr"已经完成裁剪，裁剪为{i_len}行{j_len}列")
    water_dir = os.path.join(current_path, f'{ticks}_WBI_water')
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


def tif_to_png(input_path, output_path):
    try:
        image = Image.open(input_path)
        image.save(output_path, "PNG")
        print(f"成功将 {input_path} 转换为 {output_path}")
    except Exception as e:
        print(f"转换失败: {e}")


def runtask(arrInputs,outDir,outName,coord_list,province=None,name=None,refine_vector=None):
    print("读取数据")
    print(f"coord_list:{coord_list}")
    inpulist = [arrInputs]
    crs, projection = coordtransform(arrInputs, coord_list)
    curtime = datetime.datetime.now().strftime("%Y_%m_%d_%H_%M_%S")
    result_dir = outDir + fr"/{curtime}"
    os.makedirs(result_dir, exist_ok=True)
    for file in inpulist:
        print(f"coord_list:{coord_list}")
        img_in_path = file
        imgname = img_in_path.split("/")[-1]
        if coord_list and len(coord_list) >= 4:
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
                print(f"裁剪失败: {e}")
        else:
            print("ClipBBOX为空，不做裁剪")
    # 水华真实值改从 spatial 库参照矢量提取（不再依赖 WATER_AUTO_HAB_SHP_PATH 文件）；
    # 任务带 VLM 精修面（refine_vector）时用精修面写 shp 覆写
    from .pg_ref import HAB_MODEL_TYPE, write_hab_shp
    from apps.foundation.geo.raster import tif_bounds_wkt_4326
    hab_shp = os.path.join(result_dir, "hab_from_pg.shp")
    if refine_vector:
        from apps.foundation.geo.ref_vector import refine_vector_to_gdf
        # 精修面为 4326，重投影到 TIF CRS 再写 shp（与 write_hab_shp 一致，避免下游错位）
        gdf = refine_vector_to_gdf(refine_vector, inpulist[0]).to_crs(crs)
        gdf.to_file(hab_shp, encoding="utf-8")
        print("已用 VLM 精修后的参照矢量面覆写水华真值面")
    else:
        write_hab_shp(HAB_MODEL_TYPE, hab_shp, crs, province, name,
                      tif_bounds_wkt=tif_bounds_wkt_4326(inpulist[0]))
    inpulist.append(hab_shp)
    tif_4326 = os.path.join(outDir, outName)
    outtif = test_shuihua(inpulist[0], inpulist[1])
    if gdal.Warp(tif_4326, inpulist[0], format="GTiff", dstSRS="EPSG:4326") is None:
        raise RuntimeError("gdalwarp 重投影失败")
    print("[result_tif]" + tif_4326)
    zsz_4326 = outtif.replace(".tif", "_4326.tif")
    if gdal.Warp(zsz_4326, outtif, format="GTiff", dstSRS="EPSG:4326") is None:
        raise RuntimeError("gdalwarp 重投影失败")
    print("[result_tif]" + zsz_4326)


def runNDVI(arrInputs, redBandNo, nirBandNo,outDir,outName,coord_list):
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
    newRasterfn = os.path.join(outDir, outName)
    print("进行NDWI水体掩膜提取")
    masktif = os.path.join(outDir, "mask_ndwi.tif")
    getmasktif(arrInputs, masktif)
    if countsize >=1000000:
        newRasterfn = getttifimg(arrInputs, newRasterfn, outDir)
    else:
        newRasterfn = maketif(arrInputs, newRasterfn)
    print("计算完成")
    print("将计算结果剔除水体掩膜")
    delete_mask(newRasterfn, masktif)
    print("将输出结果投影坐标系转换为4326形式")
    tif_4326 = newRasterfn.replace(".tif", "_4326.tif")
    if gdal.Warp(tif_4326, newRasterfn, format="GTiff", dstSRS="EPSG:4326") is None:
        raise RuntimeError("gdalwarp 重投影失败")
    print("[result_tif]" + tif_4326)
    png_4326 = tif_4326.replace(".tif", ".png")
    tif_to_png(tif_4326, png_4326)
    print("[result_png]" + png_4326)
    result_json = tif_4326.replace(".tif", ".geojson")
    GridToVector(tif_4326, result_json)
    jsonreside(result_json)
    print("[result_json]" + result_json)
    return True


def compute(input_tif, output_dir, output_name, **kwargs):
    coord_list = kwargs.get("coord_list", [])
    province = kwargs.get("province", "") or ""
    name = kwargs.get("name", "") or ""
    refine_vector = kwargs.get("refine_vector", "") or ""
    runtask(input_tif, output_dir, output_name, coord_list, province=province, name=name,
            refine_vector=refine_vector)
    result_tif = os.path.join(output_dir, output_name)
    result_png = result_tif.replace(".tif", ".png") if result_tif.endswith(".tif") else result_tif + ".png"
    return {"tif": result_tif, "png": result_png}
