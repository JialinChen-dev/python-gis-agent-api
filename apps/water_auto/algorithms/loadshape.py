import geopandas as gpd
import os
import json
from osgeo import gdal
from PIL import Image, ImageDraw
import numpy as np


def gdf_shp(shapefile):
    # 读取Shapefile文件
    try:
        gdf = gpd.read_file(shapefile)
    except Exception as e:
        raise RuntimeError(
            f"无法读取参照矢量文件: {shapefile}（{e}）。"
            "请确认 spatial 库已导入水华真实值参照（manage.py insert_pg_data geojson --model-type 水华真实值 --province ... --name ...）"
        )
    return gdf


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


def get_srcpolygon(tempNDWItifpath, shppath, outtif=None, tiftype =None, color_tuple=None,width=3):
    gdf = gdf_shp(shppath)
    gdfvlaue = np.asarray(gdf.geometry).tolist()
    imgx_ylist = list()
    typelist = list()
    ds_tif = gdal.Open(tempNDWItifpath)
    G = ds_tif.GetGeoTransform()
    for m in range(gdf.shape[0]):
        if gdfvlaue[m].geom_type == 'Polygon':
            boundary = gdfvlaue[m].exterior  # 获取外环边界（LineString类型）
            XLIST = list(boundary.xy[0])  # 提取x坐标
            YLIST = list(boundary.xy[1])  # 提取y坐标
        elif gdfvlaue[m].geom_type == 'MultiPolygon':
            XLIST = list()
            YLIST = list()
            for poly in gdfvlaue[m].geoms:
                boundary = poly.exterior
                XLIST +=list(boundary.xy[0])
                YLIST +=list(boundary.xy[1])
        datatype = gdf.values[m][0]
        temp_list = list()
        # for vm in range(0, len(values),2):
        for vm in range(len(XLIST)):
            x = float(XLIST[vm])  # 经度
            y = float(YLIST[vm])  # 纬度
            c = 0
            dv = G[1] * G[5] - G[2] * G[4]
            imgX = (float)((G[5] * x - G[2] * y - G[0] * G[5] + G[3] * G[2]) / dv)
            imgY = (float)(-(G[4] * x - G[1] * y - G[0] * G[4] + G[3] * G[1]) / dv)
            temp_list.append([imgX, imgY])
        imgx_ylist.append(temp_list)
        typelist.append(datatype)
#    image = Image.new("RGB", (256, 256), (0, 0, 0))
    ## 进行对应的tif格式数据转换
    # gdal_arr = ds_tif.ReadAsArray()
    # array = np.rollaxis(gdal_arr, 0, 1)
    # image = Image.fromarray(array, mode='RGB')
    # draw = ImageDraw.Draw(image)
    ### 加一个输出tif展示
    if outtif !=None:
        input = gdal.Open(tempNDWItifpath)
        outtifimage = Image.new("RGB", (input.RasterXSize, input.RasterYSize), (0, 0, 0))
        drawoutif = ImageDraw.Draw(outtifimage)
    for i in imgx_ylist:
        for j in range(1, len(i)):
            # draw.line([(i[j-2][0], i[j-2][1]), (i[j-1][0], i[j-1][1]),(i[j][0], i[j][1])], fill=255, width=3)
            try:
                # if typelist[imgx_ylist.index(i)] == 'Dry':
                #     drawoutif.line([(i[j - 2][0], i[j - 2][1]), (i[j - 1][0], i[j - 1][1]), (i[j][0], i[j][1])], fill=255, width=2)
                # elif typelist[imgx_ylist.index(i)] == 'Water':
                #     drawoutif.line([(i[j - 2][0], i[j - 2][1]), (i[j - 1][0], i[j - 1][1]), (i[j][0], i[j][1])], fill=128, width=2)
                # if typelist[imgx_ylist.index(i)] == tiftype:
                drawoutif.line([(i[j - 1][0], i[j - 1][1]), (i[j][0], i[j][1])],
                               fill=color_tuple, width=width)
            except:
               pass
        # draw.line((i[0], i[1]), fill=(255, 0, 0))
#    image.show()
    if outtif != None:
        outtifimage.save(outtif)
    ### 写入地理信息####
    copyPrjTransToTif(outtif, tempNDWItifpath)


if __name__ == '__main__':
    tif = fr"D:\360Downloads\专家验证-水生态破坏\大范围\五参数\水华提取\chl-extracted.tif"
    ### 水华提取
    shpath = fr"D:\360Downloads\专家验证-水生态破坏\大范围\五参数\水华提取\真实值\HAB_visual.shp"
    ##
    outtif = f"test_draw.tif"
    color_tuple = (255, 0, 0)
    get_srcpolygon(tif,shpath,outtif,color_tuple=color_tuple)