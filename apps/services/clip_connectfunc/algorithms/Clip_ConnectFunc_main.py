from osgeo import gdal, osr, ogr
import numpy as np
from pathlib import Path
import os
import subprocess
import xml
import json
import sys
import xml.dom.minidom
from pyproj import CRS, Transformer
import rasterio
import time
from datetime import datetime
import shutil
import copy

from PIL import Image

# DB 连接仅遗留 __main__ CLI 使用；一律环境变量注入，无默认口令（fail-fast）


def tif_to_png(input_path, output_path):
    try:
        image = Image.open(input_path)
        image.save(output_path, "PNG")
        print(f"成功将 {input_path} 转换为 {output_path}")
    except Exception as e:
        print(f"转换失败: {e}")


import traceback
import time
import json
import pymysql
import datetime


def _legacy_db_connect():
    import os as _os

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
    insert_list = [(f"{os.path.splitext(InputFileNames)[0]}_{current_time}", "水资源过度开发", 3506, "GF1", "MSI", 1, Work_Status, Begin_Time,
                    End_Time, Use_Time, InputFileNames, Log_File_Name)]
    res = cursor.executemany(INSERT_sql, insert_list)
    dbConn.commit()
    cursor.close()
    dbConn.close()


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


def jsonreside(jsonPath):
    with open(jsonPath, "r", encoding='utf-8') as f:
        json_str = f.read()
        your_dict = json.loads(json_str, strict=False)
        features = your_dict['features']
        for i in features:
            c = i
            d = i['properties']['Value']
            m = 0
            if d == 0:
                features.remove(i)
        your_dict['features'] = features
    f.close()
    with open(jsonPath, "w", encoding='utf-8') as w:
        json.dump(your_dict, w)
    w.close()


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
    labelshp = ""
    for i in root.getElementsByTagName('InversionArg'):
        if i.getAttribute("name") == "ClipBBOX":
            coord_str = i.getAttribute("value")
            maxlon = float(coord_str.split(",")[2])
            maxlat = float(coord_str.split(",")[3])
            minlon = float(coord_str.split(",")[0])
            minlat = float(coord_str.split(",")[1])
            coord_list = [minlon, minlat, maxlon, maxlat]
        elif i.getAttribute("name") == 'labelname':
            labelshp = i.getAttribute("value")
            print(f"获取shp矢量地理区域范围是{labelshp}")
    print("获取coord_list成功")
    return (Inputdata, logPath, OutputDataFilePath, OutputDataFile, coord_list, labelshp)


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


class GRID:
    def read_img(self, filename):
        dataset = gdal.Open(filename)
        im_width = dataset.RasterXSize
        im_height = dataset.RasterYSize
        im_geotrans = dataset.GetGeoTransform()
        im_proj = dataset.GetProjection()
        im_data = dataset.ReadAsArray(0, 0, im_width, im_height)
        del dataset
        return im_proj, im_geotrans, im_data

    def write_img(self, filename, im_proj, im_geotrans, im_data):
        if 'int8' in im_data.dtype.name:
            datatype = gdal.GDT_Byte
        elif 'int16' in im_data.dtype.name:
            datatype = gdal.GDT_UInt16
        else:
            datatype = gdal.GDT_Float32

        if len(im_data.shape) == 3:
            im_bands, im_height, im_width = im_data.shape
        else:
            im_bands, (im_height, im_width) = 1, im_data.shape

        driver = gdal.GetDriverByName("GTiff")
        dataset = driver.Create(filename, im_width, im_height, im_bands, datatype)
        dataset.SetGeoTransform(im_geotrans)
        dataset.SetProjection(im_proj)

        if im_bands == 1:
            dataset.GetRasterBand(1).WriteArray(im_data)
            dataset.GetRasterBand(1).SetNoDataValue(0)
        else:
            for i in range(im_bands):
                dataset.GetRasterBand(i + 1).WriteArray(im_data[i])

        del dataset


def NDWI(gaofenfile):
    run = GRID()
    im_proj, im_geotrans, im_data = run.read_img(gaofenfile)
    bluedata = im_data[0] * 1.0
    greendata = im_data[1] * 1.0
    reddata = im_data[2] * 1.0
    nirdata = im_data[3] * 1.0
    NDWIdata = (greendata - nirdata) / (greendata + nirdata)
    run.write_img("temp_NDWI.tif", im_proj, im_geotrans, NDWIdata)


def Func_threshold(thresholdvalue):
    inputpath = "temp_NDWI.tif"
    run = GRID()
    im_proj, im_geotrans, im_data = run.read_img(inputpath)
    im_data[im_data > thresholdvalue] = 1
    im_data[im_data <= thresholdvalue] = 0
    re_im_data = np.nan_to_num(im_data)
    run.write_img("water_classifition.tif", im_proj, im_geotrans, re_im_data)


def Raster2Shp():
    try:
        print("正在栅格转面。。。")
        out_shp = "Water.shp"
        ds_raster = gdal.Open("water_classifition.tif")
        band_raster = ds_raster.GetRasterBand(1)
        proj_raster = osr.SpatialReference()
        proj_raster.ImportFromWkt(ds_raster.GetProjection())
        driver = ogr.GetDriverByName("ESRI Shapefile")
        if os.path.exists(out_shp):
            driver.DeleteDataSource(out_shp)
        polygon = driver.CreateDataSource(out_shp)
        layer_polygon = polygon.CreateLayer("Shp", srs=proj_raster, geom_type=ogr.wkbMultiPolygon)
        new_field = ogr.FieldDefn('value', ogr.OFTReal)
        layer_polygon.CreateField(new_field)
        gdal.FPolygonize(band_raster, None, layer_polygon, 0)
        for feature in layer_polygon:
            class_value = feature.GetField('value')
            if class_value == 0:
                layer_polygon.DeleteFeature(feature.GetFID())
        polygon.SyncToDisk()
        polygon = None
        return 3
    except:
        return 0


def addPolygon(simplePolygon, out_lyr, strdata):
    featureDefn = out_lyr.GetLayerDefn()
    polygon = ogr.CreateGeometryFromWkb(simplePolygon)
    out_feat = ogr.Feature(featureDefn)
    out_feat.SetGeometry(polygon)
    out_feat.SetField("RiverType", strdata)
    out_lyr.CreateFeature(out_feat)


def multipoly2poly(inputshp, outputshp):
    gdal.UseExceptions()
    driver = ogr.GetDriverByName('ESRI Shapefile')
    in_ds = driver.Open(inputshp, 0)
    in_lyr = in_ds.GetLayer()
    if os.path.exists(outputshp):
        driver.DeleteDataSource(outputshp)
    out_ds = driver.CreateDataSource(outputshp)

    SpatialReference = in_lyr.GetSpatialRef()
    out_lyr = out_ds.CreateLayer(inputshp, SpatialReference, geom_type=ogr.wkbMultiLineString)

    oName = ogr.FieldDefn("RiverType", ogr.OFTString)
    out_lyr.CreateField(oName, 1)

    for in_feat in in_lyr:
        geom = in_feat.GetGeometryRef()
        class_value = in_feat.GetField('RiverType')
        if geom is None:
            continue
        print(geom.GetGeometryName())
        if geom.GetGeometryName() == 'MULTILINESTRING':
            for geom_part in geom:
                addPolygon(geom_part.ExportToWkb(), out_lyr, class_value)
        else:
            addPolygon(geom.ExportToWkb(), out_lyr, class_value)


def del_file(path_data):
    for i in os.listdir(path_data):
        file_data = path_data + "\\" + i
        if os.path.isfile(file_data) == True:
            os.remove(file_data)
        else:
            del_file(file_data)


def buffer(inShp, fname, bdistance):
    import geopandas as gpd

    gdf = gpd.read_file(inShp)
    if gdf.empty:
        gdf.to_file(fname)
        return
    gdf = gdf.copy()
    gdf["geometry"] = gdf.geometry.buffer(float(bdistance))
    gdf = gdf[~gdf.geometry.isna() & ~gdf.geometry.is_empty]
    gdf.to_file(fname)


def intersection(roadShp, borderShp, fname):
    import geopandas as gpd

    gdf_road = gpd.read_file(roadShp)
    gdf_border = gpd.read_file(borderShp)
    if gdf_road.empty or gdf_border.empty:
        # 与 OGR Layer.Intersection 语义一致：任一输入为空 → 空输出（原实现产出空层）
        gpd.GeoDataFrame(geometry=gpd.GeoSeries(dtype="geometry"), crs=gdf_road.crs).to_file(fname)
        return
    if gdf_border.crs is not None and gdf_road.crs is not None and gdf_border.crs != gdf_road.crs:
        gdf_border = gdf_border.to_crs(gdf_road.crs)
    # geopandas overlay 内部用 STRtree 空间索引，替代 OGR 无索引的图层相交（O(n×m)）。
    # make_valid=False：保持与原 OGR 相同的几何处理（不自动修复无效几何）。
    out = gpd.overlay(gdf_road, gdf_border, how="intersection", make_valid=False)
    out = out[~out.geometry.isna() & ~out.geometry.is_empty]
    gpd.GeoDataFrame(geometry=out.geometry, crs=out.crs).to_file(fname)


def erase_shapes(to_erase, eraser, out_file):
    import geopandas as gpd

    gdf1 = gpd.read_file(to_erase)
    gdf2 = gpd.read_file(eraser)
    if gdf1.empty or gdf2.empty:
        gdf1.to_file(out_file, encoding="GBK")
        return
    if gdf2.crs is not None and gdf1.crs is not None and gdf2.crs != gdf1.crs:
        gdf2 = gdf2.to_crs(gdf1.crs)
    # 与旧逻辑等价（gdf1 各要素 减去 gdf2 并集），但走 STRtree；make_valid=False 保持 OGR 语义
    out = gpd.overlay(gdf1, gdf2, how="difference", make_valid=False)
    out = out[~out.geometry.isna() & ~out.geometry.is_empty]
    gpd.GeoDataFrame(geometry=out.geometry, crs=out.crs).to_file(out_file, encoding="GBK")


def merageshp(file1, file2, outfile):
    gdal.SetConfigOption("GDAL_FILENAME_IS_UTF8", "YES")
    gdal.SetConfigOption("SHAPE_ENCODING", "UTF-8")
    gdal.SetConfigOption("GDAL_FILENAME_IS_UTF8", "YES")
    gdal.SetConfigOption("SHAPE_ENCODING", "GBK")
    driver = ogr.GetDriverByName("ESRI Shapefile")
    dataSource = driver.Open(file1)
    layer = dataSource.GetLayer()

    RdataSource = driver.Open(file2)
    Rlayer = RdataSource.GetLayer()

    out_ds = driver.CreateDataSource(outfile)
    out_lyr = out_ds.CreateLayer(outfile, layer.GetSpatialRef(), ogr.wkbMultiLineString)

    oName = ogr.FieldDefn("RiverType", ogr.OFTString)
    out_lyr.CreateField(oName, 1)
    def_feature = out_lyr.GetLayerDefn()

    if len(layer) == 0:
        return
    i = 1

    for feature in layer:
        geometry = feature.GetGeometryRef()
        if geometry is None:
            continue
        out_feature = ogr.Feature(def_feature)
        out_feature.SetField("RiverType", "Water")
        out_feature.SetGeometry(geometry)
        out_lyr.ResetReading()
        out_lyr.CreateFeature(out_feature)

    for Rfeature in Rlayer:
        Rgeometry = Rfeature.GetGeometryRef()
        if Rgeometry is None:
            continue
        out_feature = ogr.Feature(def_feature)
        out_feature.SetField("RiverType", "Dry")
        out_feature.SetGeometry(Rgeometry)
        out_lyr.ResetReading()
        out_lyr.CreateFeature(out_feature)
        i = i + 1
    del dataSource, RdataSource, out_ds


from .loadshape import get_srcpolygon


def Connect(water_map, river_py, outfile, out_dir, coord_list):
    s = os.sep
    cachefile = os.getcwd()

    bufferwatermap = cachefile + s + r"water_map_buffer.shp"
    bufferriver = cachefile + s + r"river_buffer2.shp"
    water_map_clip = cachefile + s + r"water_map_clip.shp"
    tongshui_shp = cachefile + s + "tongshui.shp"
    duanshui_shp = cachefile + s + "duanshui.shp"
    bufferduanshui_shp = cachefile + s + "bufferduanshui.shp"

    if os.path.exists(cachefile + s + bufferwatermap[:-4] + ".shp"):
        bufferwatermap = cachefile + s + r"water_map_buffer.shp"

    if os.path.exists(cachefile + s + bufferriver[:-4] + ".shp"):
        bufferriver = cachefile + s + r"river_buffer.shp"
    if os.path.exists(cachefile + s + water_map_clip[:-4] + ".shp"):
        water_map_clip = cachefile + s + r"water_map_clip.shp"

    if os.path.exists(cachefile + s + tongshui_shp[:-4] + ".shp"):
        tongshui_shp = cachefile + s + r"tongshui.shp"
    if os.path.exists(cachefile + s + duanshui_shp[:-4] + ".shp"):
        duanshui_shp = cachefile + s + r"duanshui.shp"
    if os.path.exists(cachefile + s + bufferduanshui_shp[:-4] + ".shp"):
        bufferduanshui_shp = cachefile + s + r"bufferduanshui.shp"
    in_ds = ogr.Open(river_py)
    in_lyr = in_ds.GetLayer()
    SpatialRef = str(in_lyr.GetSpatialRef())
    if SpatialRef[:6] == "PROJCS":
        distance = 1000
    else:
        distance = 0.01

    buffer(river_py, bufferriver, distance)
    print(1)
    intersection(bufferriver, water_map, water_map_clip)
    print(1.5)
    buffer(water_map_clip, bufferwatermap, distance * 0.1)
    print(2)
    erase_shapes(river_py, bufferwatermap, duanshui_shp)
    print(3)
    buffer(duanshui_shp, bufferduanshui_shp, distance * 0.1)
    intersection(river_py, bufferduanshui_shp, outfile)
    print("截断水体获取完成")

    file_4326 = outfile.replace(".shp", "_4326.shp")
    try:
        os.remove(file_4326)
    except:
        pass
    if gdal.VectorTranslate(file_4326, outfile, format="ESRI Shapefile", dstSRS="EPSG:4326") is None:
        raise RuntimeError("ogr2ogr 重投影失败")
    print(fr"[result_shp]:{file_4326}")
    return file_4326


def main(gaofenfile, riverfile, outputfile, outdir, data):
    inpulist = [gaofenfile, riverfile]
    templist = data[4]
    print("输入影像框{inpulist}")
    crs, projection = coordtransform(gaofenfile, templist)
    result_dir = data[2]
    os.makedirs(result_dir, exist_ok=True)
    for file in inpulist:
        try:
            coord_list = copy.deepcopy(templist)
            print(f"coord_list:{coord_list}")
            img_in_path = file
            imgname = os.path.basename(img_in_path)
            shp_path = os.path.join(result_dir, os.path.splitext(imgname)[0] + ".shp")
            print("获取裁剪范围矢量shp")
            create_polygon(coord_list, shp_path, projection)
            out_file = os.path.join(result_dir,
                                    os.path.splitext(imgname)[0] + f"_warp{os.path.splitext(imgname)[1]}")
            filePath = img_in_path
            if not os.path.exists(filePath):
                print("输入文件不存在 @" + filePath)
            if os.path.splitext(out_file)[1] in [".tif", ".tiff", ".dat"]:
                if os.path.exists(out_file):
                    os.remove(out_file)
                if gdal.Warp(out_file, filePath, format="GTiff", outputBounds=coord_list) is None:
                    raise RuntimeError("gdalwarp 裁剪失败")
                if os.path.exists(out_file):
                    print(f"输入tif{img_in_path}剪裁成功，结果tif为{out_file}")
                else:
                    print(f"输入tif{img_in_path}剪裁失败，结果tif为{out_file}")
            else:
                if gdal.VectorTranslate(out_file, filePath, format="ESRI Shapefile", clipSrc=shp_path) is None:
                    raise RuntimeError("ogr2ogr 裁剪失败")
                if os.path.exists(out_file):
                    print(f"输入影像shp {filePath}裁剪成功")
                else:
                    print(f"输入影像shp {filePath}裁剪失败")
            inpulist[inpulist.index(img_in_path)] = out_file
        except Exception as e:
            print(f"报错原因{e} \n"
                  f"ClipBBOX为空，不做剪裁")
    inputtif = inpulist[0]
    inputshp = inpulist[1]
    print("inputtif = " + inputtif)
    if os.path.exists(inputtif):
        print(f"{inputtif} 存在")
    else:
        print(f"{inputtif} 不存在")
    NDWI(inputtif)
    thresholdvalue = 0
    Func_threshold(thresholdvalue)

    Raster2Shp()
    water_map = "Water.shp"
    river_py = inputshp
    file_4326 = Connect(water_map, river_py, outputfile, outdir, coord_list)
    output_json_path = file_4326.replace(".shp", ".geojson")
    try:
        os.remove(output_json_path)
    except:
        pass
    if gdal.VectorTranslate(output_json_path, file_4326, format="GeoJSON") is None:
        raise RuntimeError("ogr2ogr GeoJSON 导出失败")
    print("[result_json]" + output_json_path)
    return True


if __name__ == '__main__':
    try:
        data = parseXmlParam(sys.argv[1])
    except Exception as e:
        print("读取XML配置失败@" + str(e))
        exit(0)
    if len(sys.argv) == 3 and sys.argv[2] == "debug":
        pass
    else:
        logPath = data[1]
        if not os.path.exists(os.path.dirname(logPath)):
            os.makedirs(os.path.dirname(logPath))
        logfile = open(logPath, 'w+')
        sys.stdout = UnicodeStreamFilter(sys.stdout)
        pass

    print("开始计算")
    Begin_Time = datetime.datetime.today()
    Work_Status = 2
    try:
        try:
            del_file(data[2])
        except:
            pass
        outputfile = fr"{data[2]}/{data[3][0]}"
        outputfile = outputfile.replace(os.path.splitext(outputfile)[1], ".shp")
        print(fr"outputfile:{outputfile}")
        riverfile = create_shp(data[-1], data[0], "outmask.shp")
        print(fr"riverfile:{riverfile}")
        coord_list = data[4]
        print(fr"coord_list:{coord_list}")
        our_dir = data[2]
        flag = main(data[0], riverfile, outputfile, os.path.dirname(outputfile), data)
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
    datatoRSdb(Begin_Time, End_Time, Use_Time, Work_Status, data[0], data[1])
