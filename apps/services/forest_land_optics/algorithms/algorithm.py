import io
import os
import re
import random
import shutil
import subprocess
import datetime
from contextlib import redirect_stdout
from typing import Dict, List, Optional

import copy
import json
import numpy as np
import rasterio
import geopandas as gpd
from osgeo import gdal, ogr, osr

from django.conf import settings

from apps.foundation.geo.raster import clip_tif_to_bbox_4326

MASK_SHP = getattr(settings, "FOREST_LAND_OPTICS_MASK_SHP",
                   "/mnt/srcdata/model_data/ForestLand_Optics/fzdata/Mask_Shapefile.shp")
ROI_SHP = getattr(settings, "FOREST_LAND_OPTICS_ROI_SHP",
                  "/mnt/srcdata/model_data/ForestLand_Optics/pengze1.shp")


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
        print("此时输入数据为wgs84坐标系，无需转换")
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


def clip_shapefile(input_shp, output_shp, clip_shp, crs):
    gdf_shp = gpd.read_file(input_shp)
    clip_gdf = gpd.read_file(clip_shp)
    if gdf_shp.crs != clip_gdf.crs:
        gdf_shp = gdf_shp.to_crs(crs=crs)
    gdf_clipped = gpd.overlay(gdf_shp, clip_gdf, how='intersection')
    gdf_clipped.to_file(output_shp, driver='ESRI Shapefile')


def jsonreside(jsonPath, dnumber=0, jsonflag=False):
    with open(jsonPath, "r", encoding='utf-8') as f:
        json_str = f.read()
        your_dict = json.loads(json_str, strict=False)
        features = your_dict['features']
        newfeatures = []
        for i in (features):
            d = i['properties']['Value']
            if dnumber == 0:
                if d > 0:
                    newfeatures.append(i)
            else:
                if d == dnumber:
                    newfeatures.append(i)
        your_dict['features'] = newfeatures
        f.close()
    with open(jsonPath, "w", encoding='utf-8') as w:
        json.dump(your_dict, w)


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


def runtask(data):
    from .creat_shp import create_shp
    from .lingdi_v2 import main as lingdi_main

    inpulist = [data[0].split("|")[0], data[0].split("|")[1]]
    result_dir = data[2]
    os.makedirs(result_dir, exist_ok=True)
    Areaname = data[8]
    if Areaname.find("None") >= 0 or len(Areaname) == 0:
        print("Areaname is None")
        Areaname = '彭泽林地'
    else:
        print("Areaname = " + Areaname)
    inputshp = create_shp(data[5], inpulist[0], os.path.dirname(__file__) + '/outmask.shp', Areaname)
    if len(data) > 9 and data[9]:
        from apps.foundation.geo.ref_vector import refine_vector_to_gdf, write_ref_vector
        write_ref_vector(refine_vector_to_gdf(data[9], inpulist[0]), inpulist[0], inputshp)
        print("已用 VLM 精修后的参照矢量面覆写林地破坏掩膜")
    print(f"林地破坏范围获取成功{inputshp}")
    inpulist.append(inputshp)
    templist = data[4]
    print("输入栅格影像数据")
    image1_path = inpulist[0]
    image2_path = inpulist[1]
    tree_mask_path = inputshp
    result_dir = data[2]
    os.makedirs(result_dir, exist_ok=True)
    resultif1 = f'{result_dir}/{data[3][0]}'
    roi_path = ROI_SHP if os.path.exists(ROI_SHP) else None
    # 预裁剪输入影像到有效 bbox（bbox 缺省即 TIF 范围），把计算范围钳制在 TIF 内
    if len(templist) == 4:
        image1_path = clip_tif_to_bbox_4326(image1_path, f'{result_dir}/img1_bbox.tif', templist) or image1_path
        image2_path = clip_tif_to_bbox_4326(image2_path, f'{result_dir}/img2_bbox.tif', templist) or image2_path
    lingdi_main(image1_path, image2_path, roi_path=roi_path,
                mask_path=tree_mask_path, resultif1=resultif1, min_area=data[7])
    current_date = datetime.datetime.now().date()
    date_str = current_date.strftime('%Y%m%d%H%M%S')
    seed_value = int(date_str)
    random.seed(seed_value)
    random_number = random.randint(0, 100000)
    print("将输出结果投影坐标系转换为4326形式")
    tif_4326 = resultif1.replace(".tif", f"_4326{random_number}.tif")
    gdal.Warp(tif_4326, resultif1, format="GTiff", dstSRS="EPSG:4326")
    imgname = tif_4326.split("/")[-1]
    coord_list = data[4]
    if len(coord_list) == 4:
        out_file = os.path.join(result_dir, os.path.splitext(imgname)[0] + f"_warp{os.path.splitext(imgname)[1]}")
        try:
            os.remove(out_file)
        except:
            pass
        if gdal.Warp(out_file, tif_4326, format="GTiff", outputBounds=coord_list) is None:
            raise RuntimeError("gdalwarp 裁剪失败")
        print(f"输入tif{resultif1}剪裁成功，结果tif为{out_file}")
    else:
        out_file = tif_4326
        print("未提供bbox，跳过裁剪，直接使用4326结果")
    print("[result_tif]" + out_file)
    print("将结果转换为json数据")
    jsonflag = False
    result_json = out_file.replace(os.path.splitext(resultif1)[1], ".geojson")
    GridToVector(out_file, result_json)
    jsonreside(result_json, jsonflag)
    print("[result_json]" + result_json)
    print("json数据格式处理已经完成")
    print('Export completed.')
    return True


def runtask_RL_new(data):
    from .creat_shp import create_shp
    from .OcForest_RL_NEW import ocForest_RL_new

    inpulist = [data[0].split("|")[0], data[0].split("|")[1]]
    result_dir = data[2]
    os.makedirs(result_dir, exist_ok=True)
    Areaname = data[8]
    if Areaname is None or len(Areaname) == 0 or Areaname == "None":
        print("Areaname is None")
        Areaname = '彭泽林地'
        print("Areaname = " + Areaname)
    else:
        print("Areaname = " + Areaname)
    print("--start--")
    inputshp = create_shp(data[5], inpulist[0], os.path.dirname(__file__) + '/outmask.shp', Areaname)
    if len(data) > 9 and data[9]:
        from apps.foundation.geo.ref_vector import refine_vector_to_gdf, write_ref_vector
        write_ref_vector(refine_vector_to_gdf(data[9], inpulist[0]), inpulist[0], inputshp)
        print("已用 VLM 精修后的参照矢量面覆写林地破坏掩膜")
    print(f"林地破坏范围获取成功{inputshp}")
    inpulist.append(inputshp)
    templist = data[4]
    bbox_4326 = list(templist)  # coordtransform 会原地把 templist 变换为源 CRS 坐标，先保留 4326 原始 bbox
    print("输入栅格影像数据")
    print(inpulist[0])
    crs, projection = coordtransform(inpulist[0], templist)
    for file in inpulist:
        coord_list = copy.deepcopy(templist)
        print(f"coord_list:{coord_list}")
        img_in_path = file
        imgname = img_in_path.split("/")[-1]
        try:
            shp_path = os.path.join(result_dir, os.path.splitext(imgname)[0] + ".shp")
            print("获取裁剪范围矢量shp")
            create_polygon(coord_list, shp_path, projection)
            out_file = os.path.join(result_dir, os.path.splitext(imgname)[0] + f"_warp{os.path.splitext(imgname)[1]}")
            print('out_file = ' + out_file)
            filePath = img_in_path
            if os.path.splitext(out_file)[1].find(".tif") >= 0:
                try:
                    os.remove(out_file)
                except:
                    pass
                if clip_tif_to_bbox_4326(filePath, out_file, bbox_4326) is None:
                    print(f"输入tif{img_in_path}裁剪不可用，回退原图")
                else:
                    print(f"输入tif{img_in_path}剪裁成功，结果tif为{out_file}")
                    inpulist[inpulist.index(img_in_path)] = out_file
            else:
                if gdal.VectorTranslate(out_file, filePath, format="ESRI Shapefile", clipSrc=shp_path) is None:
                    raise RuntimeError("ogr2ogr 裁剪失败")
                print("输入影像shp裁剪成功")
        except Exception as e:
            print(f"报错原因{e} \n"
                  f"ClipBBOX为空，不做剪裁")
    image1_path = inpulist[0]
    result_shp = f"{result_dir}/{data[3][0]}".replace(".tif", ".shp")
    print("inpuistl[-1] = " + inpulist[-1])
    print("image1_path = " + image1_path)
    print("data[7] = " + str(data[7]))
    ocForest_RL_new(inpulist[-1], image1_path, data[7], result_shp)
    outshp = result_shp.replace(".shp", "_4326.shp")
    gdal.VectorTranslate(outshp, result_shp, format="ESRI Shapefile", dstSRS="EPSG:4326")
    print("shp矢量转为json")
    result_json = outshp.replace(".shp", ".geojson")
    try:
        os.remove(result_json)
    except:
        pass
    shp2json(outshp, result_json)
    print("[result_json]" + result_json)
    print("json数据格式处理已经完成")
    return True


def run(
    input_paths: List[str],
    bbox: Optional[List[float]] = None,
    output_dir: Optional[str] = None,
    output_name: Optional[str] = None,
    province: Optional[str] = None,
    area_name: str = "彭泽林地",
    meter: int = 200,
    judgefunction: str = "twice",
    refine_vector: Optional[str] = None,
    **kwargs,
) -> Dict[str, str]:
    if not province or province == "None":
        raise ValueError("林地破坏检测必须提供 province（用于查询林地破坏参照矢量）")
    if len(input_paths) < 2:
        raise ValueError(f"需要提供2个时相影像文件（前期/后期各一个TIF），实际收到{len(input_paths)}个: {input_paths}")

    out_dir = output_dir or os.getcwd()
    os.makedirs(out_dir, exist_ok=True)

    out_name = (output_name or "result").rsplit(".", 1)[0] + ".tif"
    log_path = os.path.join(out_dir, "algorithm.log")

    input_data = "|".join(input_paths)
    if bbox:
        if isinstance(bbox, str):
            coord_list = [float(x.strip()) for x in bbox.split(",")]
        else:
            coord_list = [float(x) for x in bbox]
    else:
        coord_list = []
    labelshp = province

    data = (
        input_data,
        log_path,
        out_dir,
        [out_name],
        coord_list,
        labelshp,
        judgefunction,
        meter,
        area_name,
        refine_vector,
    )

    captured = io.StringIO()
    with redirect_stdout(captured):
        if judgefunction == "once":
            runtask_RL_new(data)
        else:
            runtask(data)

    output = captured.getvalue()

    result = {}
    m = re.search(r"\[result_tif\](\S+)", output)
    if m:
        result["tif"] = m.group(1)
    m = re.search(r"\[result_json\](\S+)", output)
    if m:
        result["geojson"] = m.group(1)
    m = re.search(r"\[result_shp\](\S+)", output)
    if m:
        result["shp"] = m.group(1)

    if not result:
        raise RuntimeError(f"算法未产生预期输出文件\n算法输出: {output[-1000:]}")

    _ext = {"tif": ".tif", "geojson": ".geojson", "shp": ".shp"}
    for key, path in list(result.items()):
        if isinstance(path, str) and os.path.exists(path):
            dest = os.path.join(out_dir, f"forest_land_optics_result{_ext.get(key, os.path.splitext(path)[1])}")
            if os.path.abspath(path) != os.path.abspath(dest):
                shutil.copy2(path, dest)
                result[key] = dest

    return result
