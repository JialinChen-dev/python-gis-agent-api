import os
import copy
import json
import subprocess
from osgeo import gdal, ogr, osr
import numpy as np
from shapely.geometry import shape
from pyproj import Geod

from apps.foundation.geo.spectral import get_spectral_bands

from .Clip_ConnectFunc_main import (
    GRID, coordtransform, create_polygon,
    buffer, intersection, erase_shapes, merageshp, multipoly2poly,
)
from .creat_shp import create_shp


def ndwi(gaofenfile, out_path):
    run = GRID()
    im_proj, im_geotrans, im_data = run.read_img(gaofenfile)
    bands = get_spectral_bands(im_data.shape[0])
    greendata = im_data[bands["green"] - 1] * 1.0
    other_band = bands["swir"] or bands["nir"]
    otherdata = im_data[other_band - 1] * 1.0
    denom = greendata + otherdata
    denom[denom == 0] = 1e-10
    ndwi_data = (greendata - otherdata) / denom
    run.write_img(out_path, im_proj, im_geotrans, ndwi_data)


def threshold(input_path, output_path, threshold_value=0):
    run = GRID()
    im_proj, im_geotrans, im_data = run.read_img(input_path)
    im_data[im_data > threshold_value] = 1
    im_data[im_data <= threshold_value] = 0
    re_im_data = np.nan_to_num(im_data)
    run.write_img(output_path, im_proj, im_geotrans, re_im_data)


def raster2shp(input_path, output_path):
    ds_raster = gdal.Open(input_path)
    band_raster = ds_raster.GetRasterBand(1)
    proj_raster = osr.SpatialReference()
    proj_raster.ImportFromWkt(ds_raster.GetProjection())
    driver = ogr.GetDriverByName("ESRI Shapefile")
    if os.path.exists(output_path):
        driver.DeleteDataSource(output_path)
    polygon = driver.CreateDataSource(output_path)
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
    del ds_raster


def get_buffer_distance(shp_path):
    in_ds = ogr.Open(shp_path)
    in_lyr = in_ds.GetLayer()
    SpatialRef = str(in_lyr.GetSpatialRef())
    in_ds = None
    if SpatialRef[:6] == "PROJCS":
        return 1000.0
    else:
        return 0.01


def connect(water_map, river_py, outfile, work_dir):
    bufferriver = os.path.join(work_dir, "river_buffer2.shp")
    water_map_clip = os.path.join(work_dir, "water_map_clip.shp")
    bufferwatermap = os.path.join(work_dir, "water_map_buffer.shp")
    duanshui_shp = os.path.join(work_dir, "duanshui.shp")
    bufferduanshui_shp = os.path.join(work_dir, "bufferduanshui.shp")
    tongshui_shp = os.path.join(work_dir, "tongshui.shp")

    distance = get_buffer_distance(river_py)

    buffer(river_py, bufferriver, distance)
    intersection(bufferriver, water_map, water_map_clip)
    buffer(water_map_clip, bufferwatermap, distance * 0.1)
    erase_shapes(river_py, bufferwatermap, duanshui_shp)
    buffer(duanshui_shp, bufferduanshui_shp, distance * 0.1)
    erase_shapes(river_py, bufferduanshui_shp, tongshui_shp)
    intersection(river_py, bufferduanshui_shp, duanshui_shp)

    merageshpfile = os.path.join(work_dir, "merageshpfile.shp")
    merageshp(tongshui_shp, duanshui_shp, merageshpfile)
    multipoly2poly(merageshpfile, outfile)

    file_4326 = outfile.replace(".shp", "_4326.shp")
    if os.path.exists(file_4326):
        ogr.GetDriverByName("ESRI Shapefile").DeleteDataSource(file_4326)
    gdal.VectorTranslate(file_4326, outfile, dstSRS="EPSG:4326")
    return file_4326


def shp_to_geojson(shp_path, geojson_path):
    if os.path.exists(geojson_path):
        os.remove(geojson_path)
    gdal.VectorTranslate(geojson_path, shp_path, format="GeoJSON")


def calc_summary(geojson_path):
    geod = Geod(ellps='WGS84')
    with open(geojson_path, "r", encoding="utf-8") as f:
        data = json.load(f)
    features = data.get("features", [])
    total_km = 0.0
    connected_km = 0.0
    disconnected_km = 0.0
    for feat in features:
        geom = shape(feat["geometry"])
        if geom.is_empty:
            continue
        if geom.geom_type == 'MultiLineString':
            lines = list(geom.geoms)
        else:
            lines = [geom]
        geom_len = 0.0
        for line in lines:
            coords = list(line.coords)
            for i in range(len(coords) - 1):
                _, _, d = geod.inv(
                    coords[i][0], coords[i][1],
                    coords[i + 1][0], coords[i + 1][1]
                )
                geom_len += d / 1000.0
        total_km += geom_len
        river_type = feat.get("properties", {}).get("RiverType", "")
        if river_type == "Water":
            connected_km += geom_len
        elif river_type == "Dry":
            disconnected_km += geom_len
    return {
        "total_segments": len(features),
        "total_km": round(total_km, 3),
        "connected_km": round(connected_km, 3),
        "disconnected_km": round(disconnected_km, 3),
    }


def run_pipeline(tif_path, province, work_dir, db_config, bbox=None, refine_vector=None):
    os.makedirs(work_dir, exist_ok=True)

    tif_name = os.path.basename(tif_path)
    tif_base = os.path.splitext(tif_name)[0]

    clipped_tif = os.path.join(work_dir, f"{tif_base}_warp.tif")
    river_shp = os.path.join(work_dir, "river.shp")
    clipped_river = os.path.join(work_dir, "river_warp.shp")
    ndwi_path = os.path.join(work_dir, "temp_NDWI.tif")
    class_path = os.path.join(work_dir, "water_classifition.tif")
    water_shp = os.path.join(work_dir, "Water.shp")
    result_shp = os.path.join(work_dir, f"{tif_base}_result.shp")
    result_geojson = os.path.join(work_dir, f"{tif_base}_result.geojson")

    print(f"[pipeline] Querying river data for province: {province}")
    create_shp(province, tif_path, river_shp, db_config=db_config)
    if refine_vector:
        from apps.foundation.geo.ref_vector import refine_vector_to_gdf, write_ref_vector
        write_ref_vector(refine_vector_to_gdf(refine_vector, tif_path), tif_path, river_shp)
        print("已用 VLM 精修后的参照矢量面覆写河流参照面")

    coord_list = copy.deepcopy(bbox) if bbox else []
    print(f"[pipeline] Coord transform, bbox={coord_list}")
    crs, projection = coordtransform(tif_path, coord_list)

    clip_bbox = copy.deepcopy(coord_list)
    if clip_bbox:
        print(f"[pipeline] Clipping TIF to bbox")
        if os.path.exists(clipped_tif):
            os.remove(clipped_tif)
        if gdal.Warp(clipped_tif, tif_path, format="GTiff", outputBounds=clip_bbox) is None:
            raise RuntimeError("gdalwarp 裁剪失败")
        clip_src_tif = clipped_tif
    else:
        clip_src_tif = tif_path

    if clip_bbox:
        print(f"[pipeline] Clipping river SHP to bbox")
        shp_path = os.path.join(work_dir, "clip_bbox.shp")
        create_polygon(clip_bbox, shp_path, projection)
        if os.path.exists(clipped_river):
            ogr.GetDriverByName("ESRI Shapefile").DeleteDataSource(clipped_river)
        gdal.VectorTranslate(clipped_river, river_shp, clipSrc=shp_path)
        clip_src_river = clipped_river
    else:
        clip_src_river = river_shp

    print(f"[pipeline] Computing NDWI")
    ndwi(clip_src_tif, ndwi_path)

    print(f"[pipeline] Thresholding")
    threshold(ndwi_path, class_path, 0)

    print(f"[pipeline] Raster to vector (water)")
    raster2shp(class_path, water_shp)

    print(f"[pipeline] Connectivity analysis")
    result_4326 = connect(water_shp, clip_src_river, result_shp, work_dir)

    print(f"[pipeline] Converting to GeoJSON")
    shp_to_geojson(result_4326, result_geojson)

    print(f"[pipeline] Calculating summary")
    summary = calc_summary(result_geojson)

    return {
        "geojson_path": result_geojson,
        "shp_path": result_4326,
        "summary": summary,
    }
