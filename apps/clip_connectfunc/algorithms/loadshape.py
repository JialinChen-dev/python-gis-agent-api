import geopandas as gpd
import os
import json
from osgeo import gdal
from PIL import Image, ImageDraw
import numpy as np


def gdf_shp(shapefile):
    gdf = gpd.read_file(shapefile)
    return gdf


def copyPrjTransToTif(resultPath, refPath):
    refDS = gdal.Open(refPath, 0)
    GeoT = refDS.GetGeoTransform()
    projection = refDS.GetProjectionRef()
    del refDS

    rltDS = gdal.Open(resultPath, 1)
    rltDS.SetGeoTransform(GeoT)
    rltDS.SetProjection(projection)
    del rltDS


def get_srcpolygon(tempNDWItifpath, shppath, outtif=None, tiftype=None, color_tuple=None):
    gdf = gdf_shp(shppath)
    gdfvlaue = np.asarray(gdf.geometry).tolist()
    imgx_ylist = list()
    typelist = list()
    ds_tif = gdal.Open(tempNDWItifpath)
    G = ds_tif.GetGeoTransform()
    for m in range(gdf.shape[0]):
        XLIST = list(gdfvlaue[m].xy[0])
        YLIST = list(gdfvlaue[m].xy[1])
        datatype = gdf.values[m][0]
        temp_list = list()
        for vm in range(len(XLIST)):
            x = float(XLIST[vm])
            y = float(YLIST[vm])
            c = 0
            dv = G[1] * G[5] - G[2] * G[4]
            imgX = (float)((G[5] * x - G[2] * y - G[0] * G[5] + G[3] * G[2]) / dv)
            imgY = (float)(-(G[4] * x - G[1] * y - G[0] * G[4] + G[3] * G[1]) / dv)
            temp_list.append([imgX, imgY])
        imgx_ylist.append(temp_list)
        typelist.append(datatype)
    if outtif is not None:
        input = gdal.Open(tempNDWItifpath)
        outtifimage = Image.new("RGB", (input.RasterXSize, input.RasterYSize), (0, 0, 0))
        drawoutif = ImageDraw.Draw(outtifimage)
    for i in imgx_ylist:
        for j in range(1, len(i)):
            try:
                if typelist[imgx_ylist.index(i)] == tiftype:
                    drawoutif.line([(i[j - 1][0], i[j - 1][1]), (i[j][0], i[j][1])],
                                   fill=color_tuple, width=3)
            except:
                pass
    if outtif is not None:
        outtifimage.save(outtif)
    copyPrjTransToTif(outtif, tempNDWItifpath)


if __name__ == '__main__':
    pass
