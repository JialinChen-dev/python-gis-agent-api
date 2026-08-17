import copy
import logging
import os
import shutil
import subprocess
import time
import datetime
from typing import Dict, List, Optional

import json
import numpy as np
import rasterio
import geopandas as gpd
from osgeo import gdal, ogr, osr

logger = logging.getLogger(__name__)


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
    if isinstance(coord_list, str) and coord_list:
        coord_list = [float(x.strip()) for x in coord_list.split(",")]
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
        crs = src.crs.wkt
    src_srs = osr.SpatialReference()
    src_srs.ImportFromWkt(projection)
    is_geographic = src_srs.IsGeographic()
    if not is_geographic and len(coord_list) >= 4:
        transformer = create_transformer(None, projection)
        for i in range(0, len(coord_list), 2):
            x, y = convert_coordinates(coord_list[i+1], coord_list[i], transformer)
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
    dataset = None
    return crs, projection


def create_polygon(coord_list, shp_path, prj):
    driver = ogr.GetDriverByName("ESRI Shapefile")
    srs = osr.SpatialReference()
    srs.ImportFromWkt(prj)
    data_source = driver.CreateDataSource(shp_path)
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


def clip_shapefile(input_shp, output_shp, clip_shp, crs):
    def _read_shp(path):
        for enc in ('utf-8', 'gbk', 'gb2312'):
            try:
                return gpd.read_file(path, encoding=enc)
            except (UnicodeDecodeError, UnicodeError):
                continue
        return gpd.read_file(path)
    gdf_shp = _read_shp(input_shp)
    clip_gdf = _read_shp(clip_shp)
    if gdf_shp.crs != clip_gdf.crs:
        gdf_shp = gdf_shp.to_crs(crs=crs)
    gdf_clipped = gpd.overlay(gdf_shp, clip_gdf, how='intersection')
    gdf_clipped.to_file(output_shp, driver='ESRI Shapefile')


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


def main(input_tif, out_dir, bbox_list, province_val, area_name_val, min_polygon_area, refine_vector=None):
    from .creat_shp import create_shp
    from .OcWater_RL_NEW import OcWater_RL

    if not province_val:
        raise ValueError("河湖水面侵占检测必须提供 province（用于查询水面侵占参照矢量）")

    start_time = time.time()
    today = datetime.datetime.today()
    resultdir = os.path.join(out_dir, f"{today.year}_{today.month}_{today.day}_{today.hour}_{today.minute}_{today.second}")
    os.makedirs(resultdir, exist_ok=True)

    outshppath = os.path.splitext(input_tif)[0] + ".shp"
    outshp = create_shp(province_val, area_name_val, input_tif, outshppath)
    # 任务级覆写：VLM 精修后的参照矢量面（params.refine_vector，GeoJSON）覆写 create_shp 产物
    if refine_vector:
        from apps.foundation.geo.ref_vector import refine_vector_to_gdf, write_ref_vector
        write_ref_vector(refine_vector_to_gdf(refine_vector, input_tif), input_tif, outshp)
        print("已用 VLM 精修后的参照矢量面覆写 create_shp 产物")
    templist = copy.deepcopy(bbox_list)
    crs, projection = coordtransform(input_tif, templist)

    dsinputlist = [input_tif, outshp]
    for file in dsinputlist:
        try:
            coord_list = copy.deepcopy(templist)
            print(f"coord_list:{coord_list}")
            imgname = os.path.basename(file)
            shp_path = os.path.join(resultdir, os.path.splitext(imgname)[0] + ".shp")
            print("获取裁剪范围矢量shp")
            create_polygon(coord_list, shp_path, projection)
            out_file = os.path.join(resultdir,
                                    os.path.splitext(imgname)[0] + f"_warp{os.path.splitext(imgname)[1]}")
            if os.path.splitext(out_file)[1] in [".tif", ".TIF"]:
                if os.path.exists(out_file):
                    os.remove(out_file)
                if gdal.Warp(out_file, file, format="GTiff", outputBounds=coord_list) is None:
                    raise RuntimeError("gdalwarp 裁剪失败")
                print(f"输入tif{file}剪裁成功，结果tif为{out_file}")
            else:
                clip_shapefile(file, out_file, shp_path, crs)
                print(f"输入影像shp{file}裁剪成功")
            dsinputlist[dsinputlist.index(file)] = out_file
        except Exception as e:
            print(f"报错原因{e} \n"
                  f"ClipBBOX为空，不做剪裁")
    inputif = dsinputlist[0]
    outshp = dsinputlist[1]
    result_shp = OcWater_RL(outshp, inputif, min_polygon_area)
    outshp = result_shp.replace(".shp", "_4326.shp")
    gdal.VectorTranslate(outshp, result_shp, format="ESRI Shapefile", dstSRS="EPSG:4326")
    result_json = outshp.replace(".shp", ".geojson")
    try:
        os.remove(result_json)
    except OSError:
        pass
    shp2json(outshp, result_json)
    end_time = time.time()
    print("程序运行", end_time - start_time, "秒")
    return result_json


def run(
    input_paths: List[str],
    bbox: Optional[List[float]] = None,
    output_dir: Optional[str] = None,
    output_name: Optional[str] = None,
    province: Optional[str] = None,
    area_name: Optional[str] = None,
    min_polygon_area: int = 500,
    refine_vector: Optional[str] = None,
) -> Dict[str, str]:
    out_dir = output_dir or os.getcwd()
    os.makedirs(out_dir, exist_ok=True)

    input_tif = input_paths[0] if input_paths else ""
    bbox_list = bbox or []
    if isinstance(bbox_list, str):
        bbox_list = [float(x.strip()) for x in bbox_list.split(",")]
    province_val = province or ""
    area_name_val = area_name or ""

    result_json = main(input_tif, out_dir, bbox_list, province_val, area_name_val, min_polygon_area,
                       refine_vector=refine_vector)

    if not result_json or not isinstance(result_json, str) or not os.path.exists(result_json):
        raise RuntimeError(
            f"算法执行未生成有效结果文件: {result_json}\n"
            f"input_tif={input_tif}, bbox={bbox_list}, province={province_val}"
        )

    _ext = {"geojson": ".geojson", "tif": ".tif"}
    results = {"geojson": result_json}
    for key, path in list(results.items()):
        if isinstance(path, str):
            dest = os.path.join(out_dir, f"leg_ena_result{_ext.get(key, os.path.splitext(path)[1])}")
            if os.path.abspath(path) != os.path.abspath(dest):
                try:
                    shutil.copy2(path, dest)
                    results[key] = dest
                except OSError:
                    logger.warning("文件复制失败: %s", path)

    return results
