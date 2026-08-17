import json
from osgeo import gdal
from PIL import Image, ImageDraw
import cv2
import numpy as np

def get_polygon(tifpath, jsonpath, result_png, result_tif):
    imgx_ylist = list()
    print("获取经纬度等地理信息")
    ds_tif = gdal.Open(tifpath)
    G = ds_tif.GetGeoTransform()
    with open(jsonpath, "r", encoding='utf-8') as f:  # 'r'读  打开文件读，并关闭；jf是json文件；json文件的对象在{}中，数组在【】中
        json_str = f.read()  # f.read（）读取文件，返回给json_str
        your_dict = json.loads(json_str, strict=False)
        for j in your_dict:
            temp_list = list()
            for m in j['farming_data'][0]['farming_coordinates']:
                x = float(m['longitude'])  # 经度
                y = float(m['latitude'])  # 纬度
                c = 0
                dv = G[1] * G[5] - G[2] * G[4]
                imgX = (int)((G[5] * x - G[2] * y - G[0] * G[5] + G[3] * G[2]) / dv)
                imgY = (int)(-(G[4] * x - G[1] * y - G[0] * G[4] + G[3] * G[1]) / dv)
                temp_list.append([imgX, imgY])
            imgx_ylist.append(temp_list)
    del ds_tif

    # image = Image.new("RGB", (4579, 3496), (0, 0, 0))
    # image.save(test_tif)
    # image = Image.open(tifpath)
    # draw = ImageDraw.Draw(image)
    print("地理信息记录已经写入，现在写入json数据")
    img = cv2.imread(tifpath)
    # img = cv2.# 读取图片
    point_size = 0
    print("将json格点写入图片")
    print(f"imgx_ylist的长度为:{len(imgx_ylist)}")
    for i in imgx_ylist:
        # for j in range(2, len(i)):
        #     draw.line([(i[j-2][0], i[j-2][1]), (i[j-1][0], i[j-1][1]),(i[j][0], i[j][1])], fill=255, width=3)
        # for j in range(1, len(i)):
        #     draw.line([(i[j-1][0], i[j-1][1])], fill=255, width=10)
        # for j in range(len(i)):
        #     draw.point((i[j][0], i[j][1]), fill=255)
        for j in range(len(i)):
            point = (i[j][0], i[j][1])
            cv2.circle(img, point, point_size, (0, 255, 0), 20)
            cv2.circle(img, point, 10, (0, 0, 255), 3)
        # draw.line((i[0], i[1]), fill=(255, 0, 0))
#    cv2.imshow("img", img)
#    cv2.waitKey(4000)
    # 写入读取的图片中
    print(f"结果png生成{result_png}")
    cv2.imwrite(result_png, img)
    print(f"结果tif生成{result_tif}")
    cv2.imwrite(result_tif, img)
    print("")
    # cv2.imwrite("label_data.png", img) # 另存为
    # image.show()
    # image.save(result_png)
    return result_png, result_tif


def get_srcpolygon(tifpath, jsonpath, result_png, result_tif, outtif=None,inputdata=None):
    imgx_ylist = list()
    with open(jsonpath, "r", encoding='utf-8') as f:  # 'r'读  打开文件读，并关闭；jf是json文件；json文件的对象在{}中，数组在【】中
        json_str = f.read()  # f.read（）读取文件，返回给json_str
        your_dict = json.loads(json_str, strict=False)
    ds_tif = gdal.Open(tifpath)
    G = ds_tif.GetGeoTransform()
    for j in your_dict['features']:
        temp_list = list()
        for m in j['geometry']['coordinates'][0]:
            x = float(m[0])  # 经度
            y = float(m[1])  # 纬度
            c = 0
            dv = G[1] * G[5] - G[2] * G[4]
            imgX = (int)((G[5] * x - G[2] * y - G[0] * G[5] + G[3] * G[2]) / dv)
            imgY = (int)(-(G[4] * x - G[1] * y - G[0] * G[4] + G[3] * G[1]) / dv)
            temp_list.append([imgX, imgY])
        imgx_ylist.append(temp_list)
        d = 0
    del ds_tif

#    image = Image.new("RGB", (256, 256), (0, 0, 0))
    ## 进行对应的tif格式数据转换
    gdimage = gdal.Open(tifpath)
    gdal_arr = gdimage.ReadAsArray()
    array = np.rollaxis(gdal_arr, 0, 3)
    image = Image.fromarray(array, mode='RGB')
    draw = ImageDraw.Draw(image)
    ### 加一个输出tif展示
    if outtif !=None:
        input = gdal.Open(inputdata)
        outtifimage = Image.new("RGB", (input.RasterXSize, input.RasterYSize), (0, 0, 0))
        drawoutif = ImageDraw.Draw(outtifimage)
    for i in imgx_ylist:
        for j in range(2, len(i)):
            draw.line([(i[j-2][0], i[j-2][1]), (i[j-1][0], i[j-1][1]),(i[j][0], i[j][1])], fill=255, width=3)
            try:
                drawoutif.line([(i[j - 2][0], i[j - 2][1]), (i[j - 1][0], i[j - 1][1]), (i[j][0], i[j][1])], fill=255, width=3)
            except:
               pass
        # draw.line((i[0], i[1]), fill=(255, 0, 0))
#    image.show()
    image.save(result_png)
    image.save(result_tif)
    if outtif != None:
        outtifimage.save(outtif)
    f.close()