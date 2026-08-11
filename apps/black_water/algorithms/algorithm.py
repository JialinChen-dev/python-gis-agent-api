import datetime
import json
import os
import random
from typing import List, Optional, Dict
from PIL import Image

import numpy as np
from osgeo import gdal, ogr, osr

GDAL_DATA = os.environ.get("GDAL_DATA", "")
PROJ_LIB = os.environ.get("PROJ_LIB", "")

if GDAL_DATA:
    os.environ.setdefault("GDAL_DATA", GDAL_DATA)
if PROJ_LIB:
    os.environ.setdefault("PROJ_LIB", PROJ_LIB)

from .Black_Water_v1 import BOI_Run
from .NDWI_v1 import Ndwi_Run


def _coordtransform(tif_file: str, coord_list: list):
    dataset = gdal.Open(tif_file)
    if dataset is None:
        raise Exception(f"Failed to open TIFF file: {tif_file}")
    projection = dataset.GetProjection()
    geotransform = dataset.GetGeoTransform()
    minx, pixel_width, x_rotation, maxy, y_rotation, pixel_height = geotransform
    maxx = minx + pixel_width * dataset.RasterXSize
    miny = maxy + pixel_height * dataset.RasterYSize
    extent = [minx, miny, maxx, maxy]

    import rasterio
    with rasterio.open(tif_file) as src:
        crs = src.crs.wkt
        transform = src.transform

    source_srs = osr.SpatialReference()
    source_srs.ImportFromEPSG(4326)
    target_srs = osr.SpatialReference()
    target_srs.ImportFromWkt(projection)
    transformer = osr.CoordinateTransformation(source_srs, target_srs)

    if not (-180 <= extent[0] <= 180 and -90 <= extent[1] <= 90):
        for i in range(0, len(coord_list), 2):
            from osgeo import ogr as _ogr
            wgs84_point = _ogr.Geometry(_ogr.wkbPoint)
            wgs84_point.AddPoint(coord_list[i + 1], coord_list[i])
            target_point = wgs84_point.Clone()
            target_point.Transform(transformer)
            coord_list[i], coord_list[i + 1] = target_point.GetX(), target_point.GetY()

    if len(coord_list) != 0:
        if coord_list[2] > extent[2]:
            coord_list[2] = extent[2]
        if coord_list[0] < extent[0]:
            coord_list[0] = extent[0]
        if coord_list[1] < extent[1]:
            coord_list[1] = extent[1]
        if coord_list[3] > extent[3]:
            coord_list[3] = extent[3]

    dataset = None
    return crs, projection


def _calculate_raster_mean(file_path: str) -> float:
    ds = gdal.Open(file_path)
    if ds is None:
        raise ValueError(f"Cannot open file: {file_path}")
    band = ds.GetRasterBand(1)
    data = band.ReadAsArray()
    nodata = band.GetNoDataValue()
    if nodata is not None:
        data = np.ma.masked_equal(data, nodata)
    mean_value = float(np.mean(data))
    ds = None
    return mean_value


def _shp2json(shp_file_path: str, outjson: str):
    import geopandas as gpd
    gdf = gpd.read_file(shp_file_path)
    geojson_str = gdf.to_json()
    geojson_dict = json.loads(geojson_str)
    with open(outjson, "w") as f:
        json.dump(geojson_dict, f)


def _tif_to_png(input_path: str, output_path: str):
    try:
        ds = gdal.Open(input_path)
        if ds is None:
            return
        band = ds.GetRasterBand(1)
        data = band.ReadAsArray()
        ds = None
        data = np.nan_to_num(data, nan=0)
        if data.max() > data.min():
            data = (data - data.min()) / (data.max() - data.min()) * 255
        data = data.astype(np.uint8)
        Image.fromarray(data, mode="L").save(output_path, "PNG")
    except Exception as e:
        print(f"PNG conversion failed: {e}")


def run(
    input_paths: List[str],
    bbox: Optional[List[float]] = None,
    output_dir: Optional[str] = None,
    output_name: Optional[str] = None,
    water_shp: Optional[str] = None,
) -> Dict[str, str]:
    out_dir = output_dir or os.getcwd()
    os.makedirs(out_dir, exist_ok=True)

    tif_path = input_paths[0]
    coord_list = list(bbox) if bbox else []
    crs, projection = _coordtransform(tif_path, coord_list)

    working_tif = tif_path
    if coord_list:
        clipped_tif = os.path.join(out_dir, "clipped.tif")
        warp_opts = gdal.WarpOptions(format="GTiff",
                                     outputBounds=[coord_list[0], coord_list[1], coord_list[2], coord_list[3]])
        gdal.Warp(clipped_tif, tif_path, options=warp_opts)
        working_tif = clipped_tif

    if water_shp and os.path.exists(water_shp):
        actual_water_shp = water_shp
    else:
        _, actual_water_shp = Ndwi_Run(working_tif, out_dir)

    Tsmtif, abnormalshp = BOI_Run(out_dir, working_tif, actual_water_shp)

    current_date = datetime.datetime.now().date()
    date_str = current_date.strftime("%Y%m%d%H%M%S")
    seed_value = int(date_str)
    random.seed(seed_value)
    random_number = random.randint(0, 100000)

    outshp = abnormalshp.replace(".shp", "_4326.shp")
    if os.path.exists(abnormalshp):
        vt_opts = gdal.VectorTranslateOptions(format="ESRI Shapefile", options=["-t_srs", "EPSG:4326"])
        gdal.VectorTranslate(outshp, abnormalshp, options=vt_opts)
    result_json = outshp.replace(".shp", f"{random_number}.geojson")
    Tsm4326tif = result_json.replace(".geojson", ".tif")
    warp_opts = gdal.WarpOptions(format="GTiff", dstSRS="EPSG:4326")
    gdal.Warp(Tsm4326tif, Tsmtif, options=warp_opts)

    meandata = _calculate_raster_mean(Tsm4326tif)
    png_4326 = Tsm4326tif.replace(".tif", ".png")
    _tif_to_png(Tsm4326tif, png_4326)

    _shp2json(outshp, result_json)

    output_name = output_name or os.path.splitext(os.path.basename(tif_path))[0]
    result_tif_name = "black_water_result.tif"
    result_png_name = "black_water_result.png"
    result_json_name = "black_water_result.geojson"
    final_tif = os.path.join(out_dir, result_tif_name)
    final_png = os.path.join(out_dir, result_png_name)
    final_json = os.path.join(out_dir, result_json_name)
    if os.path.exists(Tsm4326tif):
        import shutil
        shutil.copy2(Tsm4326tif, final_tif) if os.path.abspath(Tsm4326tif) != os.path.abspath(final_tif) else None
    if os.path.exists(png_4326):
        shutil.copy2(png_4326, final_png) if os.path.abspath(png_4326) != os.path.abspath(final_png) else None
    if os.path.exists(result_json):
        shutil.copy2(result_json, final_json) if os.path.abspath(result_json) != os.path.abspath(final_json) else None

    return {
        "tif": final_tif,
        "png": final_png,
        "geojson": final_json,
        "mean": str(meandata),
    }
