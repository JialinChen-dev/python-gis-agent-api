import datetime
import json
import logging
import os
import subprocess
from typing import Dict, List, Optional

import numpy as np
import rasterio
import geopandas as gpd
from osgeo import gdal, ogr, osr

from .Atmos_Trace import Atmos2shp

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
    try:
        with rasterio.open(tif_file) as src:
            aod_data = src.read(1)
            crs = src.crs.wkt
            transform = src.transform
            wkt = src.crs.to_wkt()
        valid_mask = (aod_data > 0)
        rows, cols = np.where(valid_mask)
        aod_values = aod_data[valid_mask]
        latitudes = transform[5] + rows * transform[4]
        longitudes = transform[2] + cols * transform[0]
    except Exception as e:
        raise IOError(f"Error processing the .tif file: {e}")

    extent = [float(longitudes.min()), float(latitudes.min()), float(longitudes.max()), float(latitudes.max())]
    transformer = create_transformer(None, wkt)

    if -180 <= extent[0] <= 180 and -90 <= extent[1] <= 90:
        logger.info("输入数据为 WGS84 坐标系, 无需转换")
    else:
        for i in range(0, len(coord_list), 2):
            x, y = convert_coordinates(coord_list[i], coord_list[i+1], transformer)
            coord_list[i], coord_list[i+1] = x, y

    if coord_list:
        if coord_list[2] > extent[2]:
            coord_list[2] = extent[2]
        if coord_list[0] < extent[0]:
            coord_list[0] = extent[0]
        if coord_list[1] < extent[1]:
            coord_list[1] = extent[1]
        if coord_list[3] > extent[3]:
            coord_list[3] = extent[3]

    return crs, wkt


def shp24326(inputshp, outputshp):
    ogr.RegisterAll()
    input_ds = ogr.Open(inputshp)
    if input_ds is None:
        raise ValueError("无法打开输入的Shapefile文件")
    input_layer = input_ds.GetLayer()
    driver = ogr.GetDriverByName("ESRI Shapefile")
    output_ds = driver.CreateDataSource(outputshp)
    if output_ds is None:
        raise ValueError("无法创建输出的Shapefile文件")
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(4326)
    srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    src_srs = osr.SpatialReference()
    src_srs.ImportFromWkt(input_layer.GetSpatialRef().ExportToWkt())
    src_srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    transformer = osr.CoordinateTransformation(src_srs, srs)
    output_layer = output_ds.CreateLayer("output", srs, geom_type=input_layer.GetLayerDefn().GetGeomType())
    for i in range(input_layer.GetLayerDefn().GetFieldCount()):
        field_defn = input_layer.GetLayerDefn().GetFieldDefn(i)
        output_layer.CreateField(field_defn)
    feature = input_layer.GetNextFeature()
    while feature:
        geom = feature.GetGeometryRef()
        if geom.Transform(transformer) != 0:
            raise RuntimeError("坐标转换失败: %s" % inputshp)
        new_feature = ogr.Feature(output_layer.GetLayerDefn())
        new_feature.SetGeometry(geom)
        for i in range(output_layer.GetLayerDefn().GetFieldCount()):
            field_name = output_layer.GetLayerDefn().GetFieldDefn(i).GetName()
            new_feature.SetField(field_name, feature.GetField(field_name))
        output_layer.CreateFeature(new_feature)
        feature.Destroy()
        new_feature.Destroy()
        feature = input_layer.GetNextFeature()
    input_ds.Destroy()
    output_ds.Destroy()
    logger.info("坐标转换完成，已生成新的Shapefile文件：%s", outputshp)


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


def run(
    input_paths: List[str],
    bbox: Optional[List[float]] = None,
    output_name: Optional[str] = None,
    output_dir: Optional[str] = None,
    concavity: Optional[float] = None,
) -> Dict[str, str]:
    out_dir = output_dir or os.getcwd()
    os.makedirs(out_dir, exist_ok=True)

    inp = input_paths[0]

    now = datetime.datetime.today()
    rd = os.path.join(
        out_dir,
        f"{now.year}_{now.month:02d}_{now.day:02d}_"
        f"{now.hour:02d}_{now.minute:02d}_{now.second:02d}",
    )
    os.makedirs(rd, exist_ok=True)
    logger.info("输出目录: %s", rd)

    parsed_bbox = None
    if bbox:
        if isinstance(bbox, str):
            try:
                parts = [float(x.strip()) for x in bbox.split(",")]
                if len(parts) == 4:
                    parsed_bbox = parts
            except ValueError:
                logger.warning("bbox 格式错误, 跳过裁剪")
        elif isinstance(bbox, (list, tuple)) and len(bbox) == 4:
            parsed_bbox = list(bbox)

    if parsed_bbox:
        try:
            coordtransform(inp, parsed_bbox)
            logger.info("坐标转换完成: %s", parsed_bbox)
        except Exception as e:
            logger.warning("坐标转换异常, 跳过裁剪: %s", e)
            parsed_bbox = None

    if parsed_bbox:
        base, ext = os.path.splitext(os.path.basename(inp))
        co = os.path.join(rd, f"{base}_warp{ext}")
        try:
            ds = gdal.Warp(
                co, inp,
                format="GTiff",
                outputBounds=parsed_bbox,
                dstNodata=0,
            )
            ds = None
            if os.path.isfile(co):
                inp = co
                logger.info("裁剪完成: %s", co)
            else:
                logger.warning("gdalwarp 未生成裁剪文件, 使用原始文件继续")
        except Exception as e:
            logger.warning("gdalwarp 失败: %s, 使用原始文件继续", e)

    if concavity is not None:
        try:
            concavity = float(concavity)
            if concavity <= 0:
                concavity = None
        except (TypeError, ValueError):
            concavity = None

    try:
        result = Atmos2shp(inp, rd, output_name, concavity=concavity)
    except Exception as e:
        logger.exception("污染区域检测失败")
        raise RuntimeError(f"污染区域检测失败: {e}") from e

    if not result:
        raise RuntimeError("检测未产出有效文件")
    logger.info("自适应阈值: %.6f", result.get("threshold"))

    regions_shp = result.get("regions") or ""
    centers_shp = result.get("centers") or ""
    if not regions_shp or not os.path.isfile(regions_shp):
        raise RuntimeError("区域矢量文件不存在")

    s4326 = regions_shp.replace(".shp", "_4326.shp")
    try:
        shp24326(regions_shp, s4326)
        logger.info("重投影完成: %s", s4326)
    except Exception as e:
        logger.exception("重投影失败")
        raise RuntimeError(f"重投影失败: {e}") from e

    gj = s4326.replace(".shp", ".geojson")
    try:
        if os.path.exists(gj):
            os.remove(gj)
        shp2json(s4326, gj)
        logger.info("GeoJSON 导出完成: %s", gj)
    except Exception as e:
        logger.exception("GeoJSON 导出失败")
        raise RuntimeError(f"GeoJSON导出失败: {e}") from e

    centers_4326 = centers_shp.replace(".shp", "_4326.shp")
    centers_gj = centers_4326.replace(".shp", ".geojson")
    if os.path.isfile(centers_shp):
        try:
            shp24326(centers_shp, centers_4326)
            if os.path.exists(centers_gj):
                os.remove(centers_gj)
            shp2json(centers_4326, centers_gj)
            logger.info("质心点导出完成: %s", centers_gj)
        except Exception as e:
            logger.exception("质心点导出失败")
            centers_4326, centers_gj = "", ""

    results = {
        "shapefile": regions_shp,
        "shapefile_4326": s4326,
        "geojson": gj,
    }
    if os.path.isfile(centers_4326) and os.path.isfile(centers_gj):
        results["centers_shp"] = centers_4326
        results["centers_geojson"] = centers_gj
    _ext = {
        "shapefile": ".shp",
        "shapefile_4326": "_4326.shp",
        "geojson": ".geojson",
        "centers_shp": "_centers.shp",
        "centers_geojson": "_centers.geojson",
    }
    for key, path in list(results.items()):
        if isinstance(path, str) and os.path.exists(path):
            dest = os.path.join(out_dir, f"atmos_trace_result{_ext.get(key, os.path.splitext(path)[1])}")
            if os.path.abspath(path) != os.path.abspath(dest):
                import shutil
                shutil.copy2(path, dest)
                results[key] = dest
    return results
