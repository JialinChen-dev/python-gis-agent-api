import logging
import os
import time
import datetime
import copy
import json
from pathlib import Path
from typing import Dict, List, Optional

import numpy as np
import rasterio
import geopandas as gpd
from osgeo import gdal, ogr, osr

from apps.foundation.geo.spectral import get_spectral_bands
from .creat_shp import create_shp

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
        is_geographic = src.crs is not None and src.crs.is_geographic
        crs = src.crs.wkt
    transformer = create_transformer(None, projection)
    if is_geographic:
        print("此时输入数据为地理坐标系，无需转换")
    else:
        for i in range(0, len(coord_list), 2):
            import utm
            x, y = convert_coordinates(coord_list[i], coord_list[i+1], transformer)
            coord_list[i], coord_list[i+1] = x, y
        print(f"transfrom转换完后的坐标为{coord_list}")
    print(extent)
    if len(coord_list) == 0:
        coord_list.extend(extent)
        print(f"未提供bbox，使用影像全幅范围作为裁剪范围: {coord_list}")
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
    if not coord_list or len(coord_list) < 4:
        raise ValueError("bbox 参数缺失，无法创建裁剪范围矢量")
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


def s_shp_si(shpFile):
    out_shp = shpFile[:-4] + '_ssi' + '.shp'
    print(out_shp)
    ds = ogr.Open(shpFile, 0)
    if ds is None:
        print("打开文件 %s 失败！" % shpFile)
        return
    print("打开文件%s成功！" % shpFile)
    m_layer_count = ds.GetLayerCount()
    m_layer = ds.GetLayerByIndex(0)
    if m_layer is None:
        print("获取第%d个图层失败！\n", 0)
        return
    driver = ogr.GetDriverByName('ESRI Shapefile')
    if os.path.exists(out_shp):
        driver.DeleteDataSource(out_shp)
    outds = driver.CreateDataSource(out_shp)
    if outds is None:
        print(f"无法创建数据源: {out_shp}")
        return
    outlayer = outds.CreateLayer(out_shp[:-4], geom_type=ogr.wkbPolygon, options=["ENCODING=GBK"])
    outLayerDefn = outlayer.GetLayerDefn()
    m_layer.ResetReading()
    prosrs = m_layer.GetSpatialRef()
    inLayerDefn = m_layer.GetLayerDefn()
    for i in range(0, inLayerDefn.GetFieldCount()):
        fieldDefn = inLayerDefn.GetFieldDefn(i)
        outlayer.CreateField(fieldDefn)
    m_feature = m_layer.GetNextFeature()
    while m_feature:
        o_geometry = m_feature.GetGeometryRef()
        o_geometry = o_geometry.Union(o_geometry)
        outfeature = ogr.Feature(outLayerDefn)
        outfeature.SetGeometry(o_geometry)
        for i in range(0, outLayerDefn.GetFieldCount()):
            outfeature.SetField(outLayerDefn.GetFieldDefn(i).GetNameRef(), m_feature.GetField(i))
        outlayer.CreateFeature(outfeature)
        m_feature = m_layer.GetNextFeature()
    ds.Destroy()
    outds.Destroy()
    prjfile = (out_shp[:-4] + '.prj')
    fn = open(prjfile, 'w')
    fn.write(prosrs.ExportToWkt())
    fn.close()
    dst_shp = out_shp
    return (dst_shp)


def raster_to_vector(raster_file):
    raster_ds = gdal.Open(raster_file)
    if raster_ds is None:
        print(f"无法打开栅格文件 {raster_file}")
        return
    band = raster_ds.GetRasterBand(1)
    shp_file = raster_file.replace('.tif', '_vec.shp')
    driver = ogr.GetDriverByName('ESRI Shapefile')
    if os.path.exists(shp_file):
        driver.DeleteDataSource(shp_file)
    vector_ds = driver.CreateDataSource(shp_file)
    if vector_ds is None:
        print(f"无法创建矢量数据源: {shp_file}")
        return
    srs = osr.SpatialReference()
    srs.ImportFromWkt(raster_ds.GetProjection())
    layer = vector_ds.CreateLayer(shp_file[:-4], srs, ogr.wkbPolygon)
    field = ogr.FieldDefn('DN', ogr.OFTInteger)
    layer.CreateField(field)
    gdal.Polygonize(band, None, layer, 0, [], callback=None)
    extract_vec = extract_dn_one_features(layer, shp_file)
    raster_ds = None
    vector_ds = None
    print(f"栅格文件已成功转换为矢量文件 {shp_file}")
    return (extract_vec)


def extract_dn_one_features(layer, shp_file):
    dn_one_shp = shp_file.replace('.shp', '_dn1.shp')
    driver = ogr.GetDriverByName('ESRI Shapefile')
    if os.path.exists(dn_one_shp):
        driver.DeleteDataSource(dn_one_shp)
    srs = layer.GetSpatialRef()
    vector_ds = driver.CreateDataSource(dn_one_shp)
    if vector_ds is None:
        print(f"无法创建矢量数据源: {dn_one_shp}")
        return
    out_layer = vector_ds.CreateLayer('dn_one', srs, ogr.wkbPolygon)
    layer_defn = layer.GetLayerDefn()
    for i in range(layer_defn.GetFieldCount()):
        field_defn = layer_defn.GetFieldDefn(i)
        out_layer.CreateField(field_defn)
    for feature in layer:
        if feature.GetField('DN') == 1:
            geom = feature.GetGeometryRef().Clone()
            out_feature = ogr.Feature(out_layer.GetLayerDefn())
            out_feature.SetGeometry(geom)
            out_feature.SetField('DN', feature.GetField('DN'))
            out_layer.CreateFeature(out_feature)
            out_feature = None
    vector_ds = None
    print(f"已提取属性值为 1 的矢量要素到 {dn_one_shp}")
    return dn_one_shp


def remove_small_polygons(shp_file, min_area, result_shp):
    driver = ogr.GetDriverByName('ESRI Shapefile')
    if os.path.exists(result_shp):
        driver.DeleteDataSource(result_shp)
    vector_ds = driver.CreateDataSource(result_shp)
    if vector_ds is None:
        print(f"无法创建结果数据源: {result_shp}")
        return
    srs = None
    ds = ogr.Open(shp_file, 0)
    if ds is None:
        print(f"无法打开矢量文件 {shp_file}")
        return
    layer = ds.GetLayer()
    srs = layer.GetSpatialRef()
    out_layer = vector_ds.CreateLayer(result_shp[:-4], srs, ogr.wkbPolygon)
    layer_defn = layer.GetLayerDefn()
    for i in range(layer_defn.GetFieldCount()):
        field_defn = layer_defn.GetFieldDefn(i)
        out_layer.CreateField(field_defn)
    for feature in layer:
        geometry = feature.GetGeometryRef()
        area = geometry.GetArea()
        if area >= min_area:
            out_feature = ogr.Feature(out_layer.GetLayerDefn())
            out_feature.SetGeometry(geometry.Clone())
            for i in range(layer_defn.GetFieldCount()):
                out_feature.SetField(layer_defn.GetFieldDefn(i).GetNameRef(), feature.GetField(i))
            out_layer.CreateFeature(out_feature)
    vector_ds = None
    ds = None
    print(f"面积大于 {min_area} 平方米的多边形已输出到 {result_shp}")
    return result_shp


def S2_JBNT_Bymask(s2_name, mask, out_tif_name):
    s2_image = gdal.Open(s2_name)
    s2_data = s2_image.ReadAsArray()
    band_count = s2_image.RasterCount
    xsize = s2_image.RasterXSize
    ysize = s2_image.RasterYSize
    bands = get_spectral_bands(s2_image)
    INDEX = (s2_data[bands["nir"] - 1] - s2_data[bands["red"] - 1]) / \
            (s2_data[bands["nir"] - 1] + s2_data[bands["red"] - 1])
    JBNT_INDEX = np.where(INDEX < 0.2, 1, 0)  # 1=疑似占用（NDVI<0.2）
    jsonflag = False
    out_dir = os.path.dirname(out_tif_name)
    if mask is None:
        print("无裁剪")
        data_type = s2_image.GetRasterBand(1).DataType
        driver = gdal.GetDriverByName("GTiff")
        out_tif = driver.Create(out_tif_name, xsize, ysize, 1, data_type)
        out_tif.SetProjection(s2_image.GetProjection())
        out_tif.SetGeoTransform(s2_image.GetGeoTransform())
        out_tif.GetRasterBand(1).WriteArray(JBNT_INDEX)
        out_tif.GetRasterBand(1).SetNoDataValue(-99999)
        gdal.SetConfigOption("COMPRESS_OVERVIEW", "DEFLATE")
        out_tif.BuildOverviews("AVERAGE", overviewlist=[2, 4, 8, 16])
        out_tif.FlushCache()
        out_tif = None
        target_fw = raster_to_vector(out_tif_name)
        result_tif = out_tif_name
    else:
        print("正在裁剪")
        data_type = s2_image.GetRasterBand(1).DataType
        oldname = os.path.join(out_dir, "JBNT_old.tif")
        out_tif_name_clip = out_tif_name
        driver = gdal.GetDriverByName("GTiff")
        out_tif = driver.Create(oldname, xsize, ysize, 1, data_type)
        out_tif.SetProjection(s2_image.GetProjection())
        out_tif.SetGeoTransform(s2_image.GetGeoTransform())
        out_tif.GetRasterBand(1).WriteArray(JBNT_INDEX)
        out_tif.GetRasterBand(1).SetNoDataValue(-99999)
        ds = gdal.Warp(out_tif_name_clip, out_tif, format='GTiff',
                       cutlineDSName=mask,
                       cropToCutline=True,
                       cutlineWhere=None, dstNodata=0)
        gdal.SetConfigOption("COMPRESS_OVERVIEW", "DEFLATE")
        out_tif.FlushCache()
        try:
            ds.BuildOverviews("AVERAGE", overviewlist=[2, 4, 8, 16])
            ds.FlushCache()
        except Exception as e:
            logger.warning("裁剪结果金字塔构建失败: %s", e)
            target_fw = raster_to_vector(oldname)
            result_tif = oldname
        else:
            target_fw = raster_to_vector(out_tif_name_clip)
            result_tif = out_tif_name_clip
            jsonflag = True
    return target_fw, result_tif, jsonflag


def tif_to_png(input_path, output_path):
    try:
        from PIL import Image as PILImage
        ds = gdal.Open(input_path)
        if ds is None:
            print(f"无法打开: {input_path}")
            return
        band = ds.GetRasterBand(1)
        data = band.ReadAsArray()
        ds = None
        data = np.nan_to_num(data, nan=0)
        if data.max() > data.min():
            data = (data - data.min()) / (data.max() - data.min()) * 255
        data = data.astype(np.uint8)
        PILImage.fromarray(data, mode="L").save(output_path, "PNG")
    except Exception as e:
        print(f"PNG转换失败: {e}")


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
    print(os.getcwd())
    result_dir = data[2]
    try:
        inputpath = data[0].split("|")[0]
        inputshp = data[0].split("|")[1]
    except (IndexError, ValueError):
        inputpath = data[0]
        inputshp = ""
    if data[6] in (None, "None", ""):
        if not inputshp:
            raise ValueError(
                "耕地占用检测必须提供耕地红线参照：请上传红线矢量文件，"
                "或提供 province 参数（用于查询耕地红线）"
            )
    else:
        inputshp = create_shp(data[6], data[7], inputpath, os.path.join(result_dir, "input.shp"))
        print(f"耕地红线范围获取成功{inputshp}")
    if len(data) > 8 and data[8]:
        from apps.foundation.geo.ref_vector import refine_vector_to_gdf, write_ref_vector
        write_ref_vector(refine_vector_to_gdf(data[8], inputpath), inputpath, inputshp)
        print("已用 VLM 精修后的参照矢量面覆写耕地红线")
    coord_list = data[4]
    crs, projection = coordtransform(inputpath, coord_list)
    inpulist = [inputpath, inputshp]
    print(f"输入影像框{inpulist}")
    for file in inpulist:
        print(f"coord_list:{coord_list}")
        img_in_path = file
        imgname = os.path.basename(img_in_path)
        stem = os.path.splitext(imgname)[0]
        ext = os.path.splitext(imgname)[1]
        try:
            shp_path = os.path.join(result_dir, stem + "_bbox.shp")
            print("获取裁剪范围矢量shp")
            create_polygon(coord_list, shp_path, projection)
            out_file = os.path.join(result_dir, stem + f"_warp{ext}")
            filePath = img_in_path
            if ext == ".tif":
                try:
                    Warp(filePath, shp_path, out_file)
                except Exception as e:
                    print(f"Warp失败: {e}")
                print(f"输入tif{img_in_path}剪裁成功，结果tif为{out_file}")
            else:
                clip_shapefile(file, out_file, shp_path, crs)
                print("输入影像shp裁剪成功")
            inpulist[inpulist.index(img_in_path)] = out_file
        except Exception as e:
            print(f"报错原因{e} \n"
                  f"ClipBBOX为空，不做剪裁")
    inputpath = inpulist[0]
    inputshp = inpulist[1]
    mask = fr"{inputshp}"
    print(data[3])
    out_tif_name = result_dir + "/" + data[3][0]
    result_shp = out_tif_name.replace(".tif", ".shp")
    mask_fill = s_shp_si(mask)
    target_fw, result_tif, jsonflag = S2_JBNT_Bymask(
        fr"{inputpath}", mask_fill, out_tif_name)
    print("将输出结果投影坐标系转换为4326形式")
    tif_4326 = result_tif.replace(".tif", "_4326.tif")
    gdal.Warp(tif_4326, result_tif, dstSRS="EPSG:4326")
    if not os.path.exists(tif_4326) or os.path.getsize(tif_4326) == 0:
        raise RuntimeError("EPSG:4326 重投影失败: 输出文件未生成")
    print("[result_tif]" + tif_4326)
    png_4326 = tif_4326.replace(".tif", ".png")
    tif_to_png(tif_4326, png_4326)
    print("进行png图片生成")
    print("[result_png]" + png_4326)
    negative_one_shp = target_fw
    if negative_one_shp:
        result_shp = remove_small_polygons(negative_one_shp, data[5], result_shp)
        if result_shp is None:
            print("remove_small_polygons 失败，跳过矢量转换")
            return True
        outshp = result_shp.replace(".shp", "_4326.shp")
        try:
            print(f"[DEBUG] 尝试打开源Shapefile: {result_shp}, 文件存在: {os.path.exists(result_shp)}")
            src_ds = ogr.Open(result_shp)
            if src_ds is None:
                print(f"无法打开源Shapefile: {result_shp}")
                return True
            src_layer = src_ds.GetLayer()
            if src_layer is None:
                print(f"无法获取源图层: {result_shp}")
                return True
            src_srs = src_layer.GetSpatialRef()
            tgt_srs = osr.SpatialReference()
            tgt_srs.ImportFromEPSG(4326)
            tgt_srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
            src_srs_std = osr.SpatialReference()
            src_srs_std.ImportFromWkt(src_srs.ExportToWkt())
            src_srs_std.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
            if os.path.exists(outshp):
                ogr.GetDriverByName("ESRI Shapefile").DeleteDataSource(outshp)
            print(f"[DEBUG] 尝试创建目标数据源: {outshp}, 目录存在: {os.path.exists(os.path.dirname(outshp))}")
            tgt_ds = ogr.GetDriverByName("ESRI Shapefile").CreateDataSource(outshp)
            if tgt_ds is None:
                print(f"无法创建目标数据源: {outshp}")
                return True
            tgt_layer = tgt_ds.CreateLayer("result", geom_type=ogr.wkbPolygon, srs=tgt_srs)
            src_layer_defn = src_layer.GetLayerDefn()
            for i in range(src_layer_defn.GetFieldCount()):
                tgt_layer.CreateField(src_layer_defn.GetFieldDefn(i))
            coord_transform = osr.CoordinateTransformation(src_srs_std, tgt_srs)
            for feat in src_layer:
                geom = feat.GetGeometryRef()
                if geom.Transform(coord_transform) != 0:
                    print(f"[DEBUG] 坐标转换失败: {outshp}")
                    return True
                feat.SetGeometry(geom)
                tgt_layer.CreateFeature(feat)
            src_ds = tgt_ds = None
        except Exception as e:
            print(f"ogr2ogr API 替代失败: {e}")
        print("shp矢量转为json")
        result_json = outshp.replace(".shp", ".geojson")
        if os.path.exists(result_json):
            os.remove(result_json)
        shp2json(outshp, result_json)
        print("[result_json]" + result_json)
        print("json数据格式处理已经完成")
    return True


def _collect_results(output_dir: str) -> Dict[str, str]:
    result = {}
    output_path = Path(output_dir)
    if not output_path.exists():
        return result
    for f in sorted(output_path.glob("*")):
        if f.is_file():
            suffix = f.suffix.lstrip(".").lower()
            if suffix in ("tif", "png", "shp", "geojson", "dbf", "prj", "shx"):
                result[f.name] = str(f)
    return result


def run(
    input_paths: List[str],
    bbox: Optional[List[float]] = None,
    output_dir: Optional[str] = None,
    output_name: Optional[str] = None,
    min_polygon: int = 500,
    province: Optional[str] = None,
    area_name: Optional[str] = None,
    refine_vector: Optional[str] = None,
) -> Dict[str, str]:
    out_dir = output_dir or os.getcwd()
    os.makedirs(out_dir, exist_ok=True)

    tif_path = input_paths[0]
    shp_path = input_paths[1] if len(input_paths) > 1 else ""

    input_data = tif_path
    if shp_path:
        input_data = f"{tif_path}|{shp_path}"

    log_path = os.path.join(out_dir, "process.log")
    out_tif_name = (output_name or "resultout.tif").rsplit(".", 1)[0] + ".tif"
    out_shp_name = "resultout.shp"

    coord_list = list(bbox) if bbox else []
    hot_shp = province or "None"
    area_name = area_name or ""

    data = [
        input_data,
        log_path,
        out_dir,
        [out_tif_name, out_shp_name],
        coord_list,
        min_polygon,
        hot_shp,
        area_name,
        refine_vector,
    ]

    logger.info("算法开始执行: input=%s, bbox=%s, output_dir=%s", input_paths, bbox, out_dir)
    runtask(data)
    logger.info("算法执行完成")

    result = _collect_results(out_dir)
    _ext_map = {".geojson": ".geojson", ".tif": ".tif", ".png": ".png", ".shp": ".shp"}
    import shutil
    final_result = {}
    for key, path in list(result.items()):
        if isinstance(path, str) and os.path.exists(path):
            ext = os.path.splitext(key)[1].lower()
            if ext in _ext_map:
                dest = os.path.join(out_dir, f"leg_occupy_land_result{ext}")
                if os.path.abspath(path) != os.path.abspath(dest):
                    shutil.copy2(path, dest)
                final_result[f"leg_occupy_land_result{ext}"] = dest
    return final_result
