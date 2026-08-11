# from osgeo import gdal
# import rasterio
# import numpy as np
# from rasterio.plot import show
#
# # 打开四波段影像
# with rasterio.open('four_band_image.tif') as src:
#     bands = [src.read(i + 1) for i in range(4)]
#
# # 假设我们要合并第一和第三波段（红和蓝）
# combined = np.dstack((bands[0], bands[2], bands[3]))
#
# # 创建一个新的Rasterio DatasetWriter来保存三波段影像
# profile = src.profile
# profile.update(count=3)

import os,sys
import cv2
import numpy as np
from skimage import io#使用IO库读取tif图片
from PIL import Image


def is_black_image(img,threshold =10):
    pixels = img
    result_2 = [sum(t) for t in pixels]
    avg = sum(result_2)#像素全为0的，计算的像素和为0；
    if avg < threshold:
        return True
    return False

def tif_jpg_transform(file_path_name, bgr_savepath_name):
    is_black=[]
    img = io.imread(file_path_name)#读取文件名
    img_max = img.max()
    if img_max > 0:
        img = img / img_max#使其所有值不大于一
    else:
        os.remove(file_path_name)
        return
    img = img * 255 - 0.001  # 减去0.001防止变成负整型
    img = img.astype(np.uint8)#强制转换成8位整型
    # img = np.array([img,img,img])
    # img = img.transpose(1,2,0)
    print(img.shape)  # 显示图片大小和深度
    b = img[:, :, 0]  # 读取蓝通道
    g = img[:, :, 1]  # 读取绿通道
    r = img[:, :, 2]  # 读取红通道

    bgr = cv2.merge([r, g, b])  # 通道拼接
    if not is_black_image(b+g+r):
        cv2.imwrite(bgr_savepath_name, bgr) #图片存储
    if is_black_image(b+g+r):
        os.remove(file_path_name)


def main_mask(tif_file_path, outtif_dir):
    tif_fileList = os.listdir(tif_file_path)
    for tif_file in tif_fileList:
        file_path_name = tif_file_path + '/' + tif_file
        # jpg_path = r'G:\weihai\test_20250106\three_channel' + '/' + tif_file.split('.')[0] + '.tif'  # .jpg图片的保存路径
        jpg_path = outtif_dir + '/' + tif_file  # .jpg图片的保存路径
        tif_jpg_transform(file_path_name, jpg_path)


# tif_file_path = r"G:/weihai/test_20250106\split"# 为tif图片的文件夹路径
# outtif_dir = r'G:/weihai/test_20250106/three_channel'
# main_mask(tif_file_path, outtif_dir)
# # tif_fileList = os.listdir(tif_file_path)
#
# for tif_file in tif_fileList:
#     file_path_name = tif_file_path + '/' + tif_file
#     jpg_path = r'G:\weihai\test_20250106\three_channel' + '/' + tif_file.split('.')[0] + '.tif' #.jpg图片的保存路径
#     tif_jpg_transform(file_path_name, jpg_path)

