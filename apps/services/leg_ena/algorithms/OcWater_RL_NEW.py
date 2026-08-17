import logging
import os

import numpy as np
from osgeo import gdal, ogr, osr
from scipy.ndimage import gaussian_filter1d
from scipy.signal import savgol_filter

from apps.foundation.geo.spectral import get_spectral_bands

logger = logging.getLogger(__name__)


def _otsu_threshold(values, bins=256):
    """大津法自适应阈值：最大化类间方差。

    参照 OpenCV cv.threshold(THRESH_OTSU)（https://docs.opencv.org/4.x/d7/d4d/tutorial_py_thresholding.html）
    与 scikit-image threshold_otsu 的直方图实现思路（项目内 atmos_trace 同款实现）。
    """
    hist, bin_edges = np.histogram(values, bins=bins)
    bin_centers = (bin_edges[:-1] + bin_edges[1:]) / 2.0
    hist = hist.astype(np.float64)
    total = hist.sum()
    if total <= 0:
        return float(values.mean())
    prob = hist / total
    cum_q = np.cumsum(prob)
    cum_m = np.cumsum(bin_centers * prob)
    total_mean = cum_m[-1]
    q1 = cum_q[:-1]
    q2 = 1.0 - q1
    with np.errstate(divide="ignore", invalid="ignore"):
        mean1 = np.divide(cum_m[:-1], q1, out=np.zeros_like(cum_m[:-1]), where=q1 > 0)
        mean2 = np.divide(
            total_mean - cum_m[:-1], q2, out=np.zeros_like(cum_m[:-1]), where=q2 > 0
        )
        var_between = q1 * q2 * (mean1 - mean2) ** 2
    return float(bin_centers[int(np.argmax(var_between))])


def calculate_histogram_and_find_inflection(data, band_num=1, bins=10, smooth=False):
    """
    计算波段直方图并寻找拐点

    参数:
        dataset: GDAL数据集
        band_num: 波段号(从1开始)
        bins: 直方图分组数
        smooth: 是否对直方图进行平滑

    返回:
        hist: 直方图值
        bin_edges: 直方图边界
        inflection_points: 拐点像素值列表
    """
    # 获取指定波段

    # 计算直方图
    hist, bin_edges = np.histogram(data, bins=bins, density=False)

    # 计算每个bin的中心值
    bin_centers = (bin_edges[:-1] + bin_edges[1:]) / 2

    # 对直方图进行平滑处理(可选)
    if smooth:
        # 使用Savitzky-Golay滤波器或高斯滤波
        try:
            hist_smoothed = savgol_filter(hist, window_length=11, polyorder=3)
        except:
            hist_smoothed = gaussian_filter1d(hist, sigma=2)
    else:
        hist_smoothed = hist

    # 计算一阶导数
    first_derivative = np.gradient(hist_smoothed)
    inflection_indices_first = np.where(np.diff(np.sign(first_derivative)))[0]

    # 计算二阶导数
    second_derivative = np.gradient(first_derivative)

    # 寻找拐点(二阶导数过零点)
    inflection_indices = np.where(np.diff(np.sign(second_derivative)))[0]
    inflection_points = bin_centers[inflection_indices]

    return hist_smoothed, bin_centers, inflection_points



def reproject_to_wgs84(input_file, output_file):
    input_ds = ogr.Open(input_file)
    if input_ds is None:
        print(f"无法打开文件: {input_file}")
        return

    input_layer = input_ds.GetLayer()
    input_srs = input_layer.GetSpatialRef()
    input_layer.SetAttributeFilter(None)
    input_layer.ResetReading()

    output_srs = osr.SpatialReference()
    output_srs.ImportFromEPSG(4326)
    output_srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    input_srs_std = osr.SpatialReference()
    input_srs_std.ImportFromWkt(input_srs.ExportToWkt())
    input_srs_std.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)

    coord_transform = osr.CoordinateTransformation(input_srs_std, output_srs)

    driver = ogr.GetDriverByName('ESRI Shapefile')
    output_ds = driver.CreateDataSource(output_file)

    if output_ds is None:
        print(f"无法创建文件: {output_file}")
        input_ds = None
        return

    # 创建输出图层
    output_layer = output_ds.CreateLayer('reprojected', geom_type=input_layer.GetGeomType(), srs=output_srs,
                                         options=["ENCODING=UTF-8"])

    # 复制输入图层的属性表结构到输出图层
    input_layer_defn = input_layer.GetLayerDefn()
    for i in range(input_layer_defn.GetFieldCount()):
        field_defn = input_layer_defn.GetFieldDefn(i)
        output_layer.CreateField(field_defn)

    # 逐个读取输入图层的要素并进行投影转换
    for feature in input_layer:
        geom = feature.GetGeometryRef()

        # 进行投影转换（轴序已显式设置为传统 lon/lat 顺序，无需交换坐标）
        geom.Transform(coord_transform)

        # 创建输出要素并设置几何形状
        output_feature = ogr.Feature(output_layer.GetLayerDefn())
        output_feature.SetGeometry(geom.Clone())  # 克隆几何对象以保持输入对象不变

        # 复制输入要素的属性到输出要素
        for i in range(feature.GetFieldCount()):
            output_feature.SetField(i, feature.GetField(i))
        # 将输出要素添加到输出图层
        output_layer.CreateFeature(output_feature)

    # 关闭数据源
    input_ds = None
    output_ds = None

    print(f"已将文件 {input_file} 转换成功")


def Tif_outline(s2_name):
    raster_dataset = gdal.Open(s2_name)
    projection = raster_dataset.GetProjection()
    spatial_ref = osr.SpatialReference()
    spatial_ref.ImportFromWkt(projection)
    spatial_ref.AutoIdentifyEPSG()

    geotransform = raster_dataset.GetGeoTransform()
    width = raster_dataset.RasterXSize
    height = raster_dataset.RasterYSize
    driver = ogr.GetDriverByName("ESRI Shapefile")
    out_shp_name = s2_name.split(".tif")[0] + "-outline" + ".shp"

    vector_path = out_shp_name
    vector_dataset = driver.CreateDataSource(vector_path)
    layer_name = "boundary"
    layer = vector_dataset.CreateLayer(layer_name, srs=spatial_ref, geom_type=ogr.wkbPolygon)

    feature = ogr.Feature(layer.GetLayerDefn())
    geometry = ogr.Geometry(ogr.wkbPolygon)
    ring = ogr.Geometry(ogr.wkbLinearRing)
    ring.AddPoint(geotransform[0], geotransform[3])
    ring.AddPoint(geotransform[0] + geotransform[1] * width, geotransform[3])
    ring.AddPoint(geotransform[0] + geotransform[1] * width, geotransform[3] + geotransform[5] * height)
    ring.AddPoint(geotransform[0], geotransform[3] + geotransform[5] * height)
    ring.AddPoint(geotransform[0], geotransform[3])
    geometry.AddGeometry(ring)
    feature.SetGeometry(geometry)
    layer.CreateFeature(feature)
    print("影像外框线",vector_path)
    return vector_path


def vector_reproject(shp1):
    out_shp_name_84 = shp1.split(".shp")[0] + "-84" + ".shp"
    reproject_to_wgs84(shp1, out_shp_name_84)
    return str(out_shp_name_84)


def shp_intersect(ori_shp, tif_out):
    src_ds1 = ogr.Open(ori_shp)
    src_layer1 = src_ds1.GetLayer()
    src_ds2 = ogr.Open(tif_out)
    src_layer2 = src_ds2.GetLayer()
    out_shp_name = ori_shp.split(".shp")[0] + "-intersect" + ".shp"
    ref_srs = src_layer1.GetSpatialRef()
    driver = ogr.GetDriverByName('ESRI SHAPEFILE')
    if os.path.exists(out_shp_name):
        driver.DeleteDataSource(out_shp_name)

    intersection_shp = driver.CreateDataSource(out_shp_name)
    intersection_layer = intersection_shp.CreateLayer('intersection', srs=ref_srs, geom_type=ogr.wkbPolygon)
    src_layer1.Intersection(src_layer2, intersection_layer)
    print("相交矢量为", out_shp_name)
    return str(out_shp_name)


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
    outlayer = outds.CreateLayer(out_shp[:-4], geom_type=ogr.wkbPolygon, options=["ENCODING=GBK"])

    outLayerDefn = outlayer.GetLayerDefn()

    m_layer.ResetReading()

    prosrs = m_layer.GetSpatialRef()

    inLayerDefn = m_layer.GetLayerDefn()
    for i in range(0, inLayerDefn.GetFieldCount()):
        fieldDefn = inLayerDefn.GetFieldDefn(i)
        outlayer.CreateField(fieldDefn)

    # 整体 dissolve 合并所有掩膜要素（替代原单要素自并，避免重叠多边形重复处理）
    # 用 GEOS 级联合并（shapely.unary_union，近 O(n log n)），替代 OGR 逐条 Union（O(n²) 卡死）
    from shapely.ops import unary_union
    from shapely.wkt import loads

    m_layer.ResetReading()
    geoms = []
    m_feature = m_layer.GetNextFeature()
    while m_feature:
        g = m_feature.GetGeometryRef()
        if g is not None:
            geoms.append(loads(g.ExportToWkt()))
        m_feature = m_layer.GetNextFeature()

    if geoms:
        union_shapely = unary_union(geoms)
        union_geom = ogr.CreateGeometryFromWkt(union_shapely.wkt)
    else:
        union_geom = None

    if union_geom is not None:
        outfeature = ogr.Feature(outLayerDefn)
        outfeature.SetGeometry(union_geom)
        for i in range(0, outLayerDefn.GetFieldCount()):
            outfeature.SetField(outLayerDefn.GetFieldDefn(i).GetNameRef(), 0)
        outlayer.CreateFeature(outfeature)

    ds.Destroy()
    outds.Destroy()

    prjfile = out_shp[:-4] + '.prj'
    with open(prjfile, 'w') as fn:
        fn.write(prosrs.ExportToWkt())
    return out_shp


def raster_to_vector(raster_file):
    raster_ds = gdal.Open(raster_file)
    if raster_ds is None:
        print(f"无法打开栅格文件 {raster_file}")
        return

    band = raster_ds.GetRasterBand(1)

    # 创建矢量数据源
    shp_file = raster_file.replace('.tif', '_vec.shp')
    driver = ogr.GetDriverByName('ESRI Shapefile')
    if os.path.exists(shp_file):
        driver.DeleteDataSource(shp_file)

    vector_ds = driver.CreateDataSource(shp_file)
    srs = osr.SpatialReference()
    srs.ImportFromWkt(raster_ds.GetProjection())

    layer = vector_ds.CreateLayer(shp_file[:-4], srs, ogr.wkbPolygon)
    field = ogr.FieldDefn('DN', ogr.OFTInteger)
    layer.CreateField(field)

    # 将栅格文件多边形化并赋予属性
    gdal.Polygonize(band, None, layer, 0, [], callback=None)

    # 提取属性值为 1 的矢量（水体图斑）
    extract_vec = extract_water_features(layer, shp_file)

    # 关闭数据集
    raster_ds = None
    vector_ds = None
    vector_clean(shp_file)
    print(f"栅格文件已成功转换为矢量文件 {shp_file}")
    return extract_vec


def extract_water_features(layer, shp_file):
    negative_one_shp = shp_file.replace('.shp', '_water.shp')
    driver = ogr.GetDriverByName('ESRI Shapefile')

    if os.path.exists(negative_one_shp):
        driver.DeleteDataSource(negative_one_shp)

    # 打开空间参考系
    source_srs = layer.GetSpatialRef()
    # 动态推导 UTM 带（代替硬编码 EPSG:32649），保证任意省份/经度带下 GetArea() 单位为平方米
    extent = layer.GetExtent()
    center_lon = (extent[0] + extent[1]) / 2.0
    center_lat = (extent[2] + extent[3]) / 2.0
    utm_zone = int((center_lon + 180) / 6) + 1
    epsg = (32700 if center_lat < 0 else 32600) + utm_zone
    target_srs = osr.SpatialReference()
    target_srs.ImportFromEPSG(epsg)
    target_srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    source_srs_std = osr.SpatialReference()
    source_srs_std.ImportFromWkt(source_srs.ExportToWkt())
    source_srs_std.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)

    if source_srs != target_srs:
        coord_transform = osr.CoordinateTransformation(source_srs_std, target_srs)
    else:
        coord_transform = None

    # 创建新的矢量数据源
    vector_ds = driver.CreateDataSource(negative_one_shp)

    # 创建图层时只传入图层名称，不包括路径
    out_layer = vector_ds.CreateLayer('negative_one', target_srs, ogr.wkbPolygon)

    # 复制字段定义
    layer_defn = layer.GetLayerDefn()
    for i in range(layer_defn.GetFieldCount()):
        field_defn = layer_defn.GetFieldDefn(i)
        out_layer.CreateField(field_defn)

    # 遍历原始图层并提取属性值为 1 的要素（被侵占图斑）
    for feature in layer:
        if feature.GetField('DN') == 1:
            geom = feature.GetGeometryRef().Clone()

            # 如果需要转换坐标系，进行几何投影转换
            if coord_transform is not None:
                geom.Transform(coord_transform)

            out_feature = ogr.Feature(out_layer.GetLayerDefn())
            out_feature.SetGeometry(geom)
            out_feature.SetField('DN', feature.GetField('DN'))
            out_layer.CreateFeature(out_feature)
            out_feature = None

    vector_ds = None
    print(f"已提取属性值为 1 的矢量要素到 {negative_one_shp}")

    return negative_one_shp


def remove_small_polygons(shp_file,result_shp, min_area=0):
    # 创建结果矢量文件 result.shp
    driver = ogr.GetDriverByName('ESRI Shapefile')

    if os.path.exists(result_shp):
        driver.DeleteDataSource(result_shp)

    vector_ds = driver.CreateDataSource(result_shp)
    srs = None

    # 打开输入矢量数据源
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

    # 遍历所有要素计算面积并删除小于 min_area 平方米的多边形
    for feature in layer:
        geometry = feature.GetGeometryRef()
        area = geometry.GetArea()  # 投影坐标系下单位为平方米
        if area >= min_area:
            out_feature = ogr.Feature(out_layer.GetLayerDefn())
            out_feature.SetGeometry(geometry.Clone())
            for i in range(layer_defn.GetFieldCount()):
                out_feature.SetField(layer_defn.GetFieldDefn(i).GetNameRef(), feature.GetField(i))
            out_layer.CreateFeature(out_feature)

    # 关闭数据集
    vector_ds = None
    ds = None

    print(f"面积大于 {min_area} 平方米的多边形已输出到 {result_shp}")


def swap_coordinates(geometry):
    # 交换几何对象的经纬度坐标顺序
    if geometry.GetGeometryType() == ogr.wkbPoint:
        x, y, z = geometry.GetPoint()
        geometry.SetPoint(0, y, x, z)
    elif geometry.GetGeometryType() == ogr.wkbPolygon:
        for i in range(geometry.GetGeometryCount()):
            ring = geometry.GetGeometryRef(i)
            for j in range(ring.GetPointCount()):
                x, y, z = ring.GetPoint(j)
                ring.SetPoint(j, y, x, z)
    elif geometry.GetGeometryType() == ogr.wkbMultiPolygon:
        for i in range(geometry.GetGeometryCount()):
            polygon = geometry.GetGeometryRef(i)
            for j in range(polygon.GetGeometryCount()):
                ring = polygon.GetGeometryRef(j)
                for k in range(ring.GetPointCount()):
                    x, y, z = ring.GetPoint(k)
                    ring.SetPoint(k, y, x, z)
    return geometry


def vector_clean(shp1):
    driver = ogr.GetDriverByName('ESRI Shapefile')
    driver.DeleteDataSource(shp1)


def tiff_clean(tif):
    driver = gdal.GetDriverByName('GTiff')
    driver.Delete(tif)


def S2_HHQZ_Bymask(s2_name, mask):
    # 1. 预处理输入数据
    base_name = s2_name.split(".tif")[0]

    # 2. 计算裁剪范围（合并投影和相交操作）
    tif_outline=Tif_outline(s2_name)
    tif_outline_84 = vector_reproject(tif_outline)
    mask_84 = vector_reproject(mask)
    shp_in = shp_intersect(mask_84, tif_outline_84)
    vector_clean(tif_outline)
    vector_clean(tif_outline_84)
    vector_clean(mask_84)
    # 3. 裁剪输入影像（直接使用文件名，避免重复打开）

    out_tif_name_clip = f"{base_name}-HH_clip.tif"
    gdal.Warp(
        out_tif_name_clip,
        s2_name,  # 直接传递文件名
        format="GTiff",
        cutlineDSName=shp_in,
        cropToCutline=True,
        cutlineWhere=None,
        dstNodata=0,
    )

    # 4. 计算水体指数（MNDWI, Xu 2006；无 SWIR 传感器回退 NDWI, McFeeters 1996）
    ds = gdal.Open(out_tif_name_clip)
    try:
        xsize, ysize = ds.RasterXSize, ds.RasterYSize
        bands = get_spectral_bands(ds)
        Green = ds.GetRasterBand(bands["green"]).ReadAsArray().astype(np.float32)
        if bands["swir"]:
            INDEX = (Green - ds.GetRasterBand(bands["swir"]).ReadAsArray().astype(np.float32)) / \
                    (Green + ds.GetRasterBand(bands["swir"]).ReadAsArray().astype(np.float32) + 1e-10)
        else:
            INDEX = (Green - ds.GetRasterBand(bands["nir"]).ReadAsArray().astype(np.float32)) / \
                    (Green + ds.GetRasterBand(bands["nir"]).ReadAsArray().astype(np.float32) + 1e-10)

        # 5. 自适应阈值（Otsu 1979）：对掩膜内有效 MNDWI 值求最优分割阈值。
        #    水体 = MNDWI > th；被侵占区域 = 掩膜内 MNDWI ≤ th（原本水面现已非水）。
        NODATA_VAL = -9999
        valid = Green > 0
        index_vals = INDEX[valid]
        if index_vals.size == 0:
            raise RuntimeError("掩膜内无有效影像值，无法计算水体指数")
        th = _otsu_threshold(index_vals)
        # 回退：OTSU 在单峰分布下不稳定，超合理范围时回退到 McFeeters(1996) 固定阈值 0
        if not (-0.5 <= th <= 0.5):
            logger.warning("OTSU 阈值 %.4f 超出合理范围，回退到 0", th)
            th = 0.0
        logger.info("自适应水体阈值 th=%.4f（OTSU）", th)

        # 6. 输出被侵占区域二值化（1=被侵占/非水体，NoData=无效或水体）
        OCCUPIED = np.zeros((ysize, xsize), dtype=np.float32)
        OCCUPIED[valid & (INDEX <= th)] = 1.0
        OCCUPIED[~valid] = NODATA_VAL
        out_tif_name = f"{base_name}-HHQZ.tif"
        driver = gdal.GetDriverByName("GTiff")
        out_tif = driver.Create(out_tif_name, xsize, ysize, 1, gdal.GDT_Float32)
        out_tif.SetProjection(ds.GetProjection())
        out_tif.SetGeoTransform(ds.GetGeoTransform())
        gdal.SetConfigOption("COMPRESS_OVERVIEW", "DEFLATE")
        out_tif.GetRasterBand(1).WriteArray(OCCUPIED)
        out_tif.GetRasterBand(1).SetNoDataValue(NODATA_VAL)
        out_tif.BuildOverviews("AVERAGE", overviewlist=[2, 4, 8, 16])
        gdal.SetConfigOption("COMPRESS_OVERVIEW", None)
    finally:
        # 确保所有GDAL数据集关闭
        ds = None
        out_tif = None  # 显式释放

    # 7. 裁剪最终结果（复用shp_in避免重复计算）
    out_tif_name_result = f"{base_name}-HHQZ_result.tif"
    gdal.Warp(
        out_tif_name_result,
        out_tif_name,
        format="GTiff",
        cutlineDSName=shp_in,
        cropToCutline=True,
        cutlineWhere=None,
        dstNodata=0,
    )

    # 8. 转换为矢量并清理临时数据
    target_fw = raster_to_vector(out_tif_name_result)
    intermediate_files = [out_tif_name_clip, out_tif_name]
    for file_path in intermediate_files:
        if os.path.exists(file_path):
            os.remove(file_path)
            print(f"已删除中间文件: {file_path}")
    for vec in [tif_outline_84, mask_84, shp_in]:
        vector_clean(vec)
        print("已删除",vec)
    return target_fw, out_tif_name_result


def OcWater_RL(mask,inputif,meter):
    # 矢量掩膜
    mask_fill = s_shp_si(mask)
    # 按掩膜提取
    target_fw, ori_img = S2_HHQZ_Bymask(inputif
                                        , mask_fill)  # 2.！！！输入影像路径

    negative_one_shp = target_fw  # 替换为实际文件路径
    result_shp = negative_one_shp.replace('.shp', '_result.shp')
    if negative_one_shp:
        remove_small_polygons(negative_one_shp,result_shp, meter)  # 3. 控制最小图斑面积，默认200平方米
    else:
        print("没有有效的图层对象")
        # 4. 最终结果为后缀为-JBNT.tif以及后缀为result.SHP的矢量

    vector_clean(negative_one_shp)
    tiff_clean(ori_img)
    return result_shp
