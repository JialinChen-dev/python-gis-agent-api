#----------------------------------------------------#
#   将单张图片预测、摄像头检测和FPS测试功能
#   整合到了一个py文件中，通过指定mode进行模式的修改。
#----------------------------------------------------#
import sys
import os
import time
import cv2
import numpy as np
from PIL import Image
import xml.dom.minidom
from osgeo import gdal, osr, ogr
import json
from pathlib import Path

from .unet import Unet_ONNX, Unet
from .Get_Clip import get_Clip
from .predict import get_img_out
from .data_to_json_multi_types import get_json
from .json_to_shp_multi_types import from_json_to_shp
from .get_ployon import get_polygon, get_srcpolygon
try:
    from .Testmerge import mergetotif, new_mergetotif
except ImportError:
    mergetotif = None
    new_mergetotif = None
import traceback
import datetime
import random
import rasterio
from .water import delete_mask, getmasktif
from .Four_to_three import main_mask

# 硬编码 Linux GDAL/PROJ 路径已注释, 由 config.py 动态检测
# os.environ['GDAL_DATA']= '/usr/local/lib/python3.9/dist-packages/osgeo/data/proj'
# os.environ['PROJ_LIB'] = '/usr/local/lib/python3.9/dist-packages/osgeo/data/proj'

####生产数据库信息（仅 __main__ CLI 使用；环境变量注入，无默认口令，缺失时 fail-fast）
def _legacy_db_config():
    import os as _os
    cfg = {
        "host": _os.environ.get('MYSQL_HOST'),
        "port": int(_os.environ.get('MYSQL_PORT', 3306)),
        "user": _os.environ.get('MYSQL_USER'),
        "password": _os.environ.get('MYSQL_PASSWORD'),
        "database": _os.environ.get('MYSQL_NAME'),
    }
    missing = [k for k, v in cfg.items() if k != "port" and not v]
    if missing:
        raise RuntimeError("遗留 DB 连接需要环境变量: " + ", ".join("MYSQL_" + m.upper() for m in missing))
    return cfg


def create_transformer(wgs84_srs, raster_srs):
    source_srs = osr.SpatialReference()
    source_srs.ImportFromEPSG(4326)  # WGS84的EPSG代码为4326
    source_srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)

    target_srs = osr.SpatialReference()
    target_srs.ImportFromWkt(raster_srs)
    target_srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)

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
    if coord_list is None or len(coord_list) == 0:
        print("coord_list为空，跳过坐标转换和裁剪")
        return crs, projection
    if -180 <= extent[0] <= 180 and -90 <= extent[1] <= 90:
        print(f"此时输入数据为wgs84坐标系，无需转换")
        pass
    else:
        for i in range(0, len(coord_list), 2):
            x, y = convert_coordinates(coord_list[i], coord_list[i+1], transformer)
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


#解析算法XML配置文件，获取输入、输出等信息
def parseXmlParam(xmlPath):
    dom = xml.dom.minidom.parse(xmlPath)
    root = dom.documentElement
    inputs = root.getElementsByTagName('InputDataFile')[0].childNodes[0].data
    arrInputs = inputs.split("|")
    outDir = root.getElementsByTagName('OutputDataFilePath')[0].childNodes[0].data
    outName = root.getElementsByTagName('OutputDataFile')[0].getAttribute("value") 
#    outTif = root.getElementsByTagName('OutputDataFile')[1].getAttribute("value") 
    logPath = root.getElementsByTagName('LogInfoFile')[0].childNodes[0].data
    coord_list = list()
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
                pass
    print("获取coord_list成功")
    redBandNo = 0
    nirBandNo = 0
    args = root.getElementsByTagName('InversionArg')
    for k in range(0,len(args)):
        name = args[k].getAttribute("name")
        if name == "RedBandNo":
            redBandNo = int(args[k].getAttribute("value"))
        elif name == "NirBandNo":
            nirBandNo = int(args[k].getAttribute("value"))
        pass

    return ( arrInputs,outDir,outName,logPath,coord_list)#redBandNo,nirBandNo,


### 去除对应的外框正方形
def jsonreside(jsonPath):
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
            if d >0:
                newfeatures.append(i)
        your_dict['features'] = newfeatures
        f.close()
    with open(jsonPath, "w", encoding='utf-8') as w:
        json.dump(your_dict, w)



# 将shp矢量转换geojson
def ChangeToJson(vector,outputjson):
    print("Starting........")
    vector = vector
    output = outputjson
    # 打开矢量图层
    gdal.SetConfigOption("GDAL_FILENAME_IS_UTF8", "YES")
    gdal.SetConfigOption("SHAPE_ENCODING", "GBK")
    shp_ds = ogr.Open(vector)
    print("sadasd", shp_ds)
    shp_lyr = shp_ds.GetLayer(0)

    # 创建结果Geojson
    try:
        baseName = os.path.basename(output)
        out_driver = ogr.GetDriverByName('GeoJSON')
        out_ds = out_driver.CreateDataSource(output)
        if out_ds.GetLayer(baseName):
            out_ds.DeleteLayer(baseName)
        out_lyr = out_ds.CreateLayer(baseName, shp_lyr.GetSpatialRef())
        out_lyr.CreateFields(shp_lyr.schema)
        out_feat = ogr.Feature(out_lyr.GetLayerDefn())

        # 生成结果文件
        for feature in shp_lyr:
            out_feat.SetGeometry(feature.geometry())
            for j in range(feature.GetFieldCount()):
                out_feat.SetField(j, feature.GetField(j))
            out_lyr.CreateFeature(out_feat)

        del out_ds
        del shp_ds
    except:
        print("json文件已经生成")
    print("Success........")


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


def TEST_file(filePath,outDir,outFileName):
    count = False
    # name_classes    = ["background","aeroplane", "bicycle", "bird", "boat", "bottle", "bus", "car", "cat", "chair", "cow", "diningtable", "dog", "horse", "motorbike", "person", "pottedplant", "sheep", "sofa", "train", "tvmonitor"]
    name_classes = ["background", "1", "2"]
    unet = Unet()
    image = Image.open(filePath)
    r_image = unet.detect_image(image, count=count, name_classes=name_classes)

    if not os.path.exists(outDir):
        os.makedirs(outDir)
    outPath = os.path.join(outDir, outFileName)
    #            outtif = os.path.join(outDir,outTif)
    # 生成tif
    r_image.save(outPath)
    # if os.path.exists(outPath):
    #    print("SUCCESS")
    #    #print("[result_png]"+outPath)
    # else:
    #    #print("FAIL")
    # r_image.show()

    # extent = getExtent(filePath)
    # print("outPath = "+outPath)
    # 写入地理信息
    copyPrjTransToTif(outPath, filePath)
    ###
    outjson = os.path.splitext(outPath)[0] + ".json"
    GridToVector(outPath, outjson)
    jsonreside(outjson)
    print("json数据处理完成")


# 将分块json进行融合处理
def json_togeter(outjson_dir, endjson):
    json_list = list()
    data_list = []
    for file in os.listdir(outjson_dir):
        if file.endswith(".json"):
            json_list.append(file)
    print(json_list)

    i = 1
    for json_file in json_list:
        json_path = os.path.join(outjson_dir, json_file)
        with open(json_path, 'r') as f:
            # locals()['json_data' + str(i)] = f.read()
            # locals()['data_' + str(i)] = json.loads(locals()['json_data' + str(i)].strip())
            json_str = f.read()
            your_dict = json.loads(json_str, strict=False)
            if len(your_dict['features']) !=0:
                ###########过滤对应的无效数据
                for valueitem in your_dict['features']:
                    if valueitem['properties']['Value'] != 0:
                        data_list.append(your_dict)
                ########过滤对应的无效数据
                i += 1
                print(f"已经进行{i}个json文件融合")
                # data_list.append(your_dict)
                # i += 1
                # print(f"已经进行{i}个json文件融合")
    # json_data = json.dumps(data, ensure_ascii=False)
    if not data_list:
        logger.warning("no valid features found, skipping json merge")
        return endjson
    new_dict = dict()
    new_dict['type'] = 'FeatureCollection'
    new_dict['name'] = endjson
    new_dict['crs'] = data_list[0]['crs']
    new_dict['features'] = list()
    for i in data_list:
        for feature in i['features']:
            new_dict['features'].append(feature)
    with open(endjson, "w") as f1:
        json.dump(new_dict, f1)
        f1.close()

    return endjson


def runoutjsondir(files, Clip_tif_dir, outjson_dir, out_tif):
    for i in files:
        filePath = os.path.join(Clip_tif_dir, i)
        outFileName = i
        out_path = os.path.join(outjson_dir, outFileName)
        if not os.path.exists(out_path):
            TEST_file(filePath, outjson_dir, outFileName)
        else:
            print(f"文件{out_path}已经存在")
    print("进行json文件合并")
    json_path = json_togeter(outjson_dir, out_tif.replace(".tif", ".json"))
    return json_path

# PNG 转换为TIF
def png_to_tif(png_file, tif_file):
    input_dataset = gdal.Open(png_file)
    output_driver = gdal.GetDriverByName('GTiff')
    output_dataset = output_driver.CreateCopy(tif_file, input_dataset)
    input_dataset = None
    output_dataset = None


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


def Warp(intput_file, shp_path, out_file):
    input_raster = gdal.Open(intput_file)
    # 利用gdal.Warp进行裁剪
    result = gdal.Warp(
        out_file,
        input_raster,
        format='GTiff',
        cutlineDSName=shp_path,  # 用于裁剪的矢量
        cropToCutline=True,  # 是否使用cutlineDSName的extent作为输出的界线
        dstNodata=0  # 输出数据的nodata值
    )
    del result


#重定向标准输出，并写入到日志文件
class UnicodeStreamFilter:
    def __init__(self, target, logfile=None):
        self.target = target
        self.logfile = logfile
        self.encoding = 'utf-8'
        self.errors = 'replace'
        self.encode_to = self.target.encoding
    def write(self, s):
        if self.logfile is None:
            return
        if s == '\r' or s == '\n' or len(s) == 0:
            pass
        else:
            t = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime())
            self.logfile.write(t + "\t" + s + "\n")
            self.logfile.flush()
    def flush(self):
        if self.logfile is not None:
            self.logfile.flush()



def getExtent(rasterfn):
    dataset = gdal.Open(rasterfn)
    nXSize = dataset.RasterXSize #列数
    nYSize = dataset.RasterYSize #行数
    geot = dataset.GetGeoTransform()



    minX = geot[0] + geot[1] * 0 + geot[2] * 0
    minY = geot[3] + geot[4] * 0 + geot[5] * nYSize
    maxX = geot[0] + geot[1] * nXSize + geot[2] * 0
    maxY = geot[3] + geot[4] * 0 + geot[5] * 0

    
    return [minX,minY,maxX,maxY]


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


# 将图片进行剪裁处理
def Clip_Picture(filePath,outDir,outFileName,coord_list,proj):
    shp_path = os.path.join(outDir, os.path.splitext(outFileName)[0] + ".shp")
    print("获取裁剪范围矢量shp")
    create_polygon(coord_list, shp_path, proj)
    out_file = os.path.join(outDir, os.path.splitext(outFileName)[0] + "_warp.tif")
    Warp(filePath, shp_path, out_file)
    print("输入tif剪裁成功")
    return out_file, shp_path




def detect(filePaths,outDir,outFileName,coord_list):
        
    count  = False
   # name_classes    = ["background","aeroplane", "bicycle", "bird", "boat", "bottle", "bus", "car", "cat", "chair", "cow", "diningtable", "dog", "horse", "motorbike", "person", "pottedplant", "sheep", "sofa", "train", "tvmonitor"]
    name_classes  = ["background","1","2"]
    unet = Unet()
    sucCount = 0
    for filePath in filePaths:
        print("start detect @"+ filePath)
       #img = input(filePath)
        print("将输入数据投影坐标系转换为4326形式")
        tif_4326 = filePath.replace(".tif", "_4326.tif")
        gdal.Warp(tif_4326, filePath, dstSRS="EPSG:4326")
        if not os.path.exists(tif_4326) or os.path.getsize(tif_4326) == 0:
            raise RuntimeError("EPSG:4326 重投影失败: 输出文件未生成")
        filePath = tif_4326
        try:
            # 将tif图片转换为image三原色图片
            gdimage = gdal.Open(filePath)
            proj = gdimage.GetProjection()
            gdal_arr = gdimage.ReadAsArray()
            array = np.rollaxis(gdal_arr, 0, 3)
            image = Image.fromarray(array, mode='RGB')
        except Exception:
            print('Open Error! Try again!')        
        else:
            # 判断图片大小“：如果图片size不为256*256，则需要进行剪裁分析
            r_image = unet.detect_image(image, count=count, name_classes=name_classes)
            if not os.path.exists(outDir):
                os.makedirs(outDir)
            outPath = os.path.join(outDir, outFileName)
#            outtif = os.path.join(outDir,outTif)
		  # 生成tif
            r_image.save(outPath)
            # r_image.close()
            print(f"outPath:{outPath}")
            #if os.path.exists(outPath):
            #    print("SUCCESS")
            #    #print("[result_png]"+outPath)
            #else:
            #    #print("FAIL")
            #r_image.show()
            extent = getExtent(filePath)
            #print("outPath = "+outPath)
		  # 写入地理信息
            copyPrjTransToTif(outPath,filePath)
            # 获取剪裁范围
            coord_list = coord_list
            print(f"裁剪coord_list:{coord_list}")
            outtif = outPath
        try:
            warpfilePath, warp_shp = Clip_Picture(filePath, outDir, outFileName, coord_list, proj)
            outtif = outPath.replace("png", "tif")
            Warp(outPath, warp_shp, outtif)
        except Exception:
            print("ClipBBOX为空，不做剪裁")
            warpfilePath = filePath
            ### 剪裁结束
            # outtif = outPath.replace("png", "tif")
            # Warp(outPath, warp_shp, outtif)
            #
            if os.path.exists(outPath):
                sucCount += 1
                #print("[result_png]"+outPath +"|" + "[{0},{1},{2},{4}]".format(extent[0],extent[1],extent[2],extent[3]))
                print("将输出结果投影坐标系转换为4326形式")
                tif_4326 = outtif.replace(".tif", "_4326.tif")
                gdal.Warp(tif_4326, outtif, dstSRS="EPSG:4326")
                if not os.path.exists(tif_4326) or os.path.getsize(tif_4326) == 0:
                    raise RuntimeError("EPSG:4326 重投影失败: 输出文件未生成")
                print("[result_tif]" + tif_4326)
                # print("[result_tif]"+outtif)
                outjson = os.path.splitext(tif_4326)[0] + ".geojson"  # outPath.replace(".png",".json")
                print("begin transform json ")
                # 生成json
                GridToVector(outtif, outjson)
                jsonreside(outjson)
                print("json数据处理完成")
                if os.path.exists(outjson):
                    print("[result_json]" + outjson)
                    # 生成多边形叠加tif图
                print("生成多边形叠加tif图")
                src_png = os.path.splitext(outtif)[0] + "_src.png"
                src_tif = os.path.splitext(outtif)[0] + "_src.tif"
                inputdata = warpfilePath
                get_srcpolygon(tif_4326, outjson, src_png, src_tif)
                print("[result_png]" + src_png)
            else:
                print("detect error @ "+filePath)

            # if not outPath.endswith(".png"):
            #     pngPath = os.path.splitext(outPath)[0]+".png"
            #     # 生成png
            #     r_image.save(pngPath)
            #     print("[result_png]"+pngPath)

    return sucCount


def detect_mult(filePaths, outDir, outFileName, coord_list):
    count = False
    # name_classes    = ["background","aeroplane", "bicycle", "bird", "boat", "bottle", "bus", "car", "cat", "chair", "cow", "diningtable", "dog", "horse", "motorbike", "person", "pottedplant", "sheep", "sofa", "train", "tvmonitor"]
    name_classes = ["background", "1", "2"]
    unet = Unet()
    #修改生成结果时间解析
    outdirtime = datetime.datetime.today()  
    outDir = os.path.join(outDir,fr"{outdirtime.year}{outdirtime.month}{outdirtime.day}_{outdirtime.hour}{outdirtime.minute}{outdirtime.second}")
    os.makedirs(outDir,exist_ok=True)
    sucCount = 0
    for filePath in filePaths:
        print("start detect @" + filePath)
        ### 将数据裁剪为4326形式
        ### 坐标转换
        # print("将输入数据投影坐标系转换为4326形式")
        # tif_4326 = filePath.replace(".tif", "_4326.tif")
        # if not os.path.exists(tif_4326):
        #     ##命令行执行
        #     os.system(fr"gdalwarp -t_srs 'EPSG:4326' {filePath} {tif_4326}")
        # filePath = tif_4326
        crs, projection = coordtransform(filePath, coord_list)
        # img = input(filePath)
        # try:
        #     # 将tif图片转换为image三原色图片
        #     gdimage = gdal.Open(filePath)
        #     # RasterCount = gdimage.RasterCount
        #     proj = gdimage.GetProjection()
        #     gdal_arr = gdimage.ReadAsArray()
        #     array = np.rollaxis(gdal_arr, 0, 3)
        #     image = Image.fromarray(array, mode='RGB')
        #     del gdimage
        # except:
        #     print('Open Error! Try again!')
        # else:
        # 获取剪裁范围
        coord_list = coord_list
        print(f"裁剪coord_list:{coord_list}")
        try:
            shp_path = os.path.join(outDir, outFileName.replace(".tif", ".shp"))
            print("获取裁剪范围矢量shp")
            create_polygon(coord_list, shp_path, projection)
            out_file = os.path.join(outDir, outFileName.replace(".tif", "_warp.tif"))
            Warp(filePath, shp_path, out_file)
            print("输入tif剪裁成功")
            filePath = out_file
        except Exception:
            print("ClipBBOX为空，不做剪裁")
        # ******************原始影像裁剪过程已经结束
        if not os.path.exists(outDir):
            os.makedirs(outDir)
        inputdata = filePath
        inputdataset = gdal.Open(inputdata)
        inputRasterCount = inputdataset.RasterCount
        del inputdataset
        maskflag = False
        masktif = inputdata.replace(".tif", "mask.tif")
        if inputRasterCount > 3:
            print("波段数大于3，符合NDWI波段要求，进行水体淹模提取")
            getmasktif(inputdata, masktif)
            maskflag = True
        out_dir = outDir
        out_tif_name = outFileName
        out_tif = os.path.join(out_dir, out_tif_name)
        tif_name = inputdata.split("/")[-1].split("_warp")[0]
        time = datetime.datetime.today()
        coord_group = ""
        if len(coord_list) != 0:
            coord_group = f"{[coord_list[0], coord_list[1], coord_list[2], coord_list[3]]}_" \
                          f"{random.randint(1, 10)}A{random.randint(1, 10)}B{random.randint(1, 10)}C"
        Clip_tif_dir = os.path.join(out_dir, os.path.splitext(outFileName)[0], coord_group, "Clip_tif")
        print("将图片进行剪裁处理")
        hang, lie = get_Clip(inputdata, Clip_tif_dir)
        reClip_tif_dir = Clip_tif_dir.replace("Clip_tif", "reClip_tif")
        os.makedirs(reClip_tif_dir,exist_ok=True)
        main_mask(Clip_tif_dir, reClip_tif_dir)
        print(fr"hang:{hang}")
        print(fr"lie:{lie}")
        ### 写入地理信息
        ###
        img_out_dir = Clip_tif_dir.replace("Clip_tif", "img_out")
        picjsondir = Clip_tif_dir.replace("Clip_tif", "pic_json")
        if not os.path.exists(img_out_dir):
            print("将剪裁后的图片集合进行预测")
            get_img_out(reClip_tif_dir, img_out_dir, picjsondir)
        else:
            print("预测图片集合已经生成")
        # print("进行json文件合并")
        # json_path = json_togeter(picjsondir, out_tif.replace(".tif", ".geojson"))
        # print("[result_json]" + json_path)
        # # 生成多边形叠加tif图
        # print("生成多边形叠加tif图")
        # src_png = out_tif.replace(".tif", "_src.png")
        # src_tif = out_tif.replace(".tif", "_src.tif")
        # get_srcpolygon(inputdata, json_path, src_png, src_tif)
        # copyPrjTransToTif(out_tif, inputdata)
        ## 将分块预测结果进行整合,整合成一个tif
        print("将分块切片结果文件合并")
        mergetotif(out_tif,img_out_dir, hang, lie)
        copyPrjTransToTif(out_tif, inputdata)
        if maskflag == True:
            print("检测到mask淹模数据,将生成结果剔除淹模")
            delete_mask(out_tif, masktif)
        print("将输出结果投影坐标系转换为4326形式")
        tif_4326 = out_tif.replace(".tif", "_4326.tif")
        gdal.Warp(tif_4326, out_tif, dstSRS="EPSG:4326")
        if not os.path.exists(tif_4326) or os.path.getsize(tif_4326) == 0:
            raise RuntimeError("EPSG:4326 重投影失败: 输出文件未生成")
        print("[result_tif]" + tif_4326)
        outgeojson = tif_4326.replace(".tif", ".geojson")
        GridToVector(tif_4326, outgeojson)
        jsonreside(outgeojson)
        print("[result_json]" + outgeojson)
        pngpath = out_tif.replace(".tif", ".png")
        # pngimage = Image.open(out_tif)
        # pngimage.save(pngpath)
        #### 用于制作测试图片展示
        print("[result_png]" + pngpath)
        ##############
        print(f"[resutl_img_out]:{img_out_dir}")
        sucCount = 1
        try:
            if os.path.exists(shp_path):
                print("进行中间文件移除")
                os.remove(shp_path)
                os.remove(shp_path.replace(".shp", ".dbf"))
                os.remove(shp_path.replace(".shp", ".prj"))
                os.remove(shp_path.replace(".shp", ".shx"))
        except:
            print("算法提取完成!")
#            for i in os.listdir(img_out_dir):
#                outtif = os.path.join(img_out_dir, i)
#                sucCount += 1
#                print("[result_tif]" + outtif)
    return sucCount


def datatodb(Begin_Time, End_Time, Use_Time, Work_Status, InputFileNames, Log_File_Name):
    import pymysql
    # 获取数据库连接（环境变量注入，无默认口令）
    cfg = _legacy_db_config()
    dbConn = pymysql.connect(host=cfg["host"],
                             port=cfg["port"],
                             user=cfg["user"],
                             password=cfg["password"],
                             database=cfg["database"],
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
    insert_list = [(f"{os.path.splitext(InputFileNames)[0]}_{current_time}", "围海养殖",  3401,"GF2","MSI", 1,Work_Status, Begin_Time,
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


if __name__ == "__main__":
    
    if len(sys.argv) < 2:        
        print("请输入XML配置参数")
        exit(0)   
          
    os.chdir(os.path.dirname(__file__))
    try:
        arrInputs,outDir,outName,logPath,coord_list = parseXmlParam(sys.argv[1])
    
    except Exception as e:
        print("读取XML配置失败")
        exit(0)     
    if len(sys.argv) == 3 and sys.argv[2] == "debug": 
        pass
    else:  
        if not os.path.exists( os.path.dirname(logPath) ):
            os.makedirs( os.path.dirname(logPath) )
        logfile = open(logPath,'w+')
        sys.stdout = UnicodeStreamFilter(sys.stdout, logfile)
    print("开始计算")
    Begin_Time = datetime.datetime.today()
    Work_Status = 2
    try:
        #runNDVI(arrInputs,redBandNo,nirBandNo,outDir,outName)
        test_img = gdal.Open(arrInputs[0])
        if test_img.RasterXSize == 256 and test_img.RasterYSize == 256:
            print(f"输入为单张{test_img.RasterXSize}*{test_img.RasterYSize}的图片")
            sucCount = detect(arrInputs, outDir, outName,coord_list)
        else:
            print(f"输入分辨较大图片，图片为{test_img.RasterXSize}*{test_img.RasterYSize}的图片")
            sucCount = detect_mult(arrInputs, outDir, outName,coord_list)
        if sucCount>0:
            print("SUCCESS")
            Work_Status = 4
        else:
            Work_Status = 3
            print("FAIL")
    except Exception  as e:
        print("执行错误，"+str(e))
        print(traceback.format_exc())
        Work_Status = 3
        print("FAIL")
    End_Time = datetime.datetime.today()
    Use_Time = int((End_Time - Begin_Time).total_seconds())
    ###最终数据入库操作流程
    datatodb(Begin_Time,End_Time,Use_Time,Work_Status,arrInputs[0],logPath)
    
