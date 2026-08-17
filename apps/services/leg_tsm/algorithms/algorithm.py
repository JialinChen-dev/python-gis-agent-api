import io
import logging
import os
import re
import subprocess
from contextlib import redirect_stdout
from pathlib import Path
from typing import Dict, List, Optional

import json
import math
import copy
import time
import shutil
import datetime
import random

import numpy as np
import rasterio
from PIL import Image
from osgeo import gdal, osr, ogr

import geopandas as gpd

logger = logging.getLogger(__name__)


def create_transformer(wgs84_srs, raster_srs):
    source_srs = osr.SpatialReference()
    source_srs.ImportFromEPSG(4326)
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


def coordtransform(tif_file, coord_list):
    dataset = gdal.Open(tif_file)
    if dataset is not None:
        projection = dataset.GetProjection()
        geotransform = dataset.GetGeoTransform()
        minx, pixel_width, x_rotation, maxy, y_rotation, pixel_height = geotransform
        maxx = minx + pixel_width * dataset.RasterXSize
        miny = maxy + pixel_height * dataset.RasterYSize
        extent = [minx, miny, maxx, maxy]
        dataset = None
    else:
        with rasterio.open(tif_file) as src:
            projection = src.crs.wkt
            geotransform = list(src.transform)
            pixel_width = geotransform[1]
            pixel_height = geotransform[5]
            minx = geotransform[0]
            maxy = geotransform[3]
            maxx = minx + pixel_width * src.width
            miny = maxy + pixel_height * src.height
            extent = [minx, miny, maxx, maxy]

    with rasterio.open(tif_file) as src:
        transform = src.transform
        crs = src.crs.wkt
    transformer = create_transformer(None, projection)
    if -180 <= extent[0] <= 180 and -90 <= extent[1] <= 90:
        print("此时输入数据为wgs84坐标系，无需转换")
    else:
        for i in range(0, len(coord_list), 2):
            x, y = convert_coordinates(coord_list[i], coord_list[i+1], transformer)
            coord_list[i], coord_list[i+1] = x, y
        print(f"transfrom转换完后的坐标为{coord_list}")
    print(extent)
    if len(coord_list) >= 4:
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


def shp2json(shp_file_path, outjson):
    for enc in ('utf-8', 'gbk', 'gb2312'):
        try:
            gdf_shp = gpd.read_file(shp_file_path, encoding=enc)
            break
        except (UnicodeDecodeError, UnicodeError):
            continue
    else:
        gdf_shp = gpd.read_file(shp_file_path)
    geojson_str = gdf_shp.to_json()
    geojson_dict = json.loads(geojson_str)
    with open(outjson, 'w') as f:
        json.dump(geojson_dict, f)


def tif_to_png(input_path, output_path):
    try:
        src = gdal.Open(input_path)
        if src is None:
            raise RuntimeError(f"无法打开 {input_path}")
        band = src.GetRasterBand(1)
        data = band.ReadAsArray()
        src = None
        if np.any(data > 0):
            p2, p98 = np.percentile(data[data > 0], (2, 98))
        else:
            p2, p98 = 0, 1
        stretched = np.clip((data - p2) / (p98 - p2) * 255, 0, 255).astype(np.uint8)
        Image.fromarray(stretched, mode="L").save(output_path, "PNG")
        print(f"成功将 {input_path} 转换为 {output_path}")
    except Exception as e:
        print(f"转换失败: {e}")


def runtask(data):
    from .TSM_v1 import Tsm_Run
    from .NDWI_v1 import Ndwi_Run
    from .creat_shp import create_shp

    result_dir = data[2]
    os.makedirs(result_dir, exist_ok=True)
    inputdata = data[0]
    maskflag = False
    imglist = [inputdata]
    labelshp = data[5]
    if (labelshp and labelshp.find("None") < 0) or (len(data) > 7 and data[7]):
        riverfile = create_shp(labelshp, data[0], os.path.join(result_dir, "outmask.shp"))
        if len(data) > 7 and data[7]:
            from apps.foundation.geo.ref_vector import refine_vector_to_gdf, write_ref_vector
            write_ref_vector(refine_vector_to_gdf(data[7], data[0]), data[0], riverfile)
            print("已用 VLM 精修后的参照矢量面覆写排污参照面")
        print(fr"riverfile:{riverfile}")
        imglist.append(riverfile)
        print("矢量掩膜数据获取成功")
        maskflag = True
    else:
        print("未提供 province 参照参数，使用 NDWI 自动水体提取模式")
    templist = data[4]
    crs, projection = coordtransform(imglist[0], templist)
    for file in imglist:
        try:
            coord_list = copy.deepcopy(templist)
            print(f"coord_list:{coord_list}")
            img_in_path = file
            imgname = os.path.basename(img_in_path)
            shp_path = os.path.join(result_dir, os.path.splitext(imgname)[0] + ".shp")
            print("获取裁剪范围矢量shp")
            create_polygon(coord_list, shp_path, projection)
            out_file = os.path.join(result_dir, os.path.splitext(imgname)[0] + f"_warp{os.path.splitext(imgname)[1]}")
            filePath = img_in_path
            if os.path.splitext(out_file)[1] == ".tif":
                if os.path.exists(out_file):
                    os.remove(out_file)
                if gdal.Warp(out_file, filePath, format="GTiff", outputBounds=coord_list) is None:
                    raise RuntimeError("gdalwarp 裁剪失败")
                print(f"输入tif{filePath}剪裁成功，结果tif为{out_file}")
                in_ras = out_file
            else:
                if gdal.VectorTranslate(out_file, filePath, format="ESRI Shapefile", clipSrc=shp_path) is None:
                    raise RuntimeError("ogr2ogr 裁剪失败")
                print("输入影像shp裁剪成功")
            imglist[imglist.index(img_in_path)] = out_file
        except Exception as e:
            print(f"报错原因{e} \n"
                  f"ClipBBOX为空，不做剪裁")
    in_ras = imglist[0]
    if maskflag == False:
        out_extraction, water_shp = Ndwi_Run(in_ras, result_dir)
        print("NDWI水体提取阈值均一化成功")
    else:
        water_shp = imglist[1]
        print("NDWI水体矢量掩膜从数据库提取成功")
    Tsmtif, abnormalshp = Tsm_Run(result_dir, in_ras, water_shp)
    print("TSM计算完成")
    print("TSMtif和abnormal矢量生成完成")
    print("矢量转换4326坐标系用于信息展示")
    print("TSM结果tif展示")
    print("将结果数据tif转换为4326格式")
    current_date = datetime.datetime.now().date()
    date_str = current_date.strftime('%Y%m%d%H%M%S')
    seed_value = int(date_str)
    random.seed(seed_value)
    random_number = random.randint(0, 100000)
    Tsm4326tif = Tsmtif.replace(".tif", f"_4326{random_number}.tif")
    gdal.Warp(Tsm4326tif, Tsmtif, format="GTiff", dstSRS="EPSG:4326")
    print("[result_tif]" + Tsm4326tif)
    png_4326 = Tsm4326tif.replace(".tif", ".png")
    tif_to_png(Tsm4326tif, png_4326)
    print("进行png图片生成")
    print("[result_png]" + png_4326)
    outshp = abnormalshp.replace(".shp", "_4326.shp")
    gdal.VectorTranslate(outshp, abnormalshp, format="ESRI Shapefile", dstSRS="EPSG:4326")
    print("shp矢量转为json")
    result_json = outshp.replace(".shp", f"{random_number}.geojson")
    shp2json(outshp, result_json)
    print("[result_json]" + result_json)
    print("json数据格式处理已经完成")
    return True


def _parse_stdout_output(stdout_text: str) -> Dict[str, str]:
    result: Dict[str, str] = {}
    patterns = {
        "tif": re.compile(r"\[result_tif\]\s*(.+)"),
        "png": re.compile(r"\[result_png\]\s*(.+)"),
        "json": re.compile(r"\[result_json\]\s*(.+)"),
    }
    for key, pat in patterns.items():
        match = pat.search(stdout_text)
        if match:
            path = match.group(1).strip()
            result[key] = path
    return result


def run(
    input_paths: List[str],
    bbox: Optional[List[float]] = None,
    output_dir: Optional[str] = None,
    output_name: Optional[str] = None,
    province: Optional[str] = None,
    refine_vector: Optional[str] = None,
) -> Dict[str, str]:
    out_dir = output_dir or os.getcwd()
    os.makedirs(out_dir, exist_ok=True)
    resolved_out = os.path.realpath(out_dir)
    if resolved_out != os.path.abspath(out_dir):
        logger.warning("输出目录为符号链接: %s -> %s", out_dir, resolved_out)

    if bbox:
        if isinstance(bbox, str):
            coord_list = [float(x.strip()) for x in bbox.split(",")]
        else:
            coord_list = list(bbox)
    else:
        coord_list = []
    input_data = input_paths[0] if input_paths else ""
    labelshp = province if province else ""
    log_path = os.path.join(out_dir, "process.log")

    data = (
        input_data,
        log_path,
        out_dir,
        [output_name or "result"],
        coord_list,
        labelshp,
        "runtask",
        refine_vector,
    )

    logger.info("执行算法: 非法排污—标准流程 (模板ID=3513)")

    captured = io.StringIO()
    with redirect_stdout(captured):
        success = runtask(data)

    stdout_text = captured.getvalue()
    logger.info("算法 stdout:\n%s", stdout_text[:2000])

    result = _parse_stdout_output(stdout_text)

    if not result:
        depth = 0
        for root, dirs, files in os.walk(out_dir):
            if depth > 5:
                break
            for f in files:
                fpath = os.path.join(root, f)
                if f.endswith("_4326.tif") or f.endswith("_TSM.tif"):
                    result.setdefault("tif", fpath)
                elif f.endswith(".png"):
                    result.setdefault("png", fpath)
                elif f.endswith(".geojson"):
                    result.setdefault("geojson", fpath)
            depth += 1

    if not success:
        logger.warning("算法返回 False，但 stdout 中可能仍有部分结果")

    _ext = {"tif": ".tif", "png": ".png", "geojson": ".geojson", "json": ".geojson"}
    for key, path in list(result.items()):
        if isinstance(path, str) and os.path.exists(path):
            dest = os.path.join(out_dir, f"leg_tsm_result{_ext.get(key, os.path.splitext(path)[1])}")
            if os.path.abspath(path) != os.path.abspath(dest):
                shutil.copy2(path, dest)
                result[key] = dest

    return result
