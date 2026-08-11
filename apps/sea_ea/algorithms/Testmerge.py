# -*- coding: utf-8 -*-
"""
 @ time: 2022/11/11 13:49
 @ file:
 @ author: QYD2001
"""
import pathlib
import os
import numpy as np
from osgeo import gdal

DType2GDAL = {"uint8": gdal.GDT_Byte,
              "uint16": gdal.GDT_UInt16,
              "int16": gdal.GDT_Int16,
              "uint32": gdal.GDT_UInt32,
              "int32": gdal.GDT_Int32,
              "float32": gdal.GDT_Float32,
              "float64": gdal.GDT_Float64,
              "cint16": gdal.GDT_CInt16,
              "cint32": gdal.GDT_CInt32,
              "cfloat32": gdal.GDT_CFloat32,
              "cfloat64": gdal.GDT_CFloat64}


def write_img(filename, im_proj, im_geotrans, im_data):
    # 判断栅格数据的数据类型
    if im_data.dtype.name in DType2GDAL:
        datatype = DType2GDAL[im_data.dtype.name]
    else:
        datatype = gdal.GDT_Float32
    # 判读数组维数
    if len(im_data.shape) == 3:
        im_bands, im_height, im_width = im_data.shape
    else:
        im_bands, (im_height, im_width) = 1, im_data.shape
    # 创建文件
    if not pathlib.Path(filename).parent.exists():
        pathlib.Path(filename).parent.mkdir(parents=True, exist_ok=True)
    driver = gdal.GetDriverByName("GTiff")  # 数据类型必须有，因为要计算需要多大内存空间
    dataset = driver.Create(filename, im_width, im_height, im_bands, datatype)

    dataset.SetGeoTransform(im_geotrans)  # 写入仿射变换参数
    dataset.SetProjection(im_proj)  # 写入投影
    if im_bands == 1:
        dataset.GetRasterBand(1).WriteArray(im_data)  # 写入数组数据
    else:
        for i in range(im_bands):
            dataset.GetRasterBand(i + 1).WriteArray(im_data[i])
    del dataset


def read_img(filename):
    dataset = gdal.Open(filename)  # 打开文件
    if dataset == None:
        raise Exception(f"cant find/open {filename}")
    im_width = dataset.RasterXSize  # 栅格矩阵的列数
    im_height = dataset.RasterYSize  # 栅格矩阵的行数
    im_Band = dataset.RasterCount  # 栅格矩阵的行数

    im_geotrans = dataset.GetGeoTransform()
    im_proj = dataset.GetProjection()
    im_data = dataset.ReadAsArray(0, 0, im_width, im_height)  # 将数据写成数组，对应栅格矩阵

    del dataset  # 关闭对象，文件dataset
    return im_proj, im_geotrans, im_data, im_width, im_height, im_Band


def imagexy2geo(im_geotrans, row, col):
    """
    相片坐标计算坐标位置
    :param im_geotrans:图像放射变换参数
    :param row: 行数
    :param col: 列数
    :return: 坐标位置
    """
    px = im_geotrans[0] + col * im_geotrans[1] + row * im_geotrans[2]
    py = im_geotrans[3] + col * im_geotrans[4] + row * im_geotrans[5]
    return [px, py]


def setGeotrans(im_geotrans, row, col):
    """
    根据影像大小重算仿射变换参数
    :param im_geotrans:
    :param row:
    :param col:
    :return: 仿射变换参数
    """
    coords00 = imagexy2geo(im_geotrans, 0, 0)
    coords01 = imagexy2geo(im_geotrans, row, 0)
    coords10 = imagexy2geo(im_geotrans, 0, col)

    trans = [0 for i in range(6)]
    trans[0] = coords00[0]
    trans[3] = coords00[1]
    trans[2] = (coords01[0] - trans[0]) / row
    trans[5] = (coords01[1] - trans[3]) / row
    trans[1] = (coords10[0] - trans[0]) / col
    trans[4] = (coords10[1] - trans[3]) / col
    return trans

# def mergetif(tifpath,tifdir):
def mergetotif(outtifpath,tifdir,hang,lie):
    image_floder = tifdir
    img_dir = os.listdir(image_floder)
    temp_dict = {}
    for i in range(hang):
        temp_dict[i] = list()
        for j in range(lie):
            for img in img_dir:
                a = int(img.split(".tif")[0].split("_")[0])
                b = int(img.split(".tif")[0].split("_")[1])
                if a == i and b == j:
                    temp_dict[i].append(img)
                    # temp_list.append(img)
    im_proj, im_geotrans, im_data1, im_width, im_height, im_Band = read_img(os.path.join(image_floder, temp_dict[0][0]))
    data_dict = dict()
    data_list = list()
    for i in range(hang):
        data_dict[i] = list()
        for vlaue in temp_dict[i]:
            # filepath1 = r"C:\Users\Admin\Desktop\fsdownload\out_dir_20240319\0_5.tif"
            # filepath2 = r"C:\Users\Admin\Desktop\fsdownload\out_dir_20240319\0_6.tif"
            # filepath3 = r"C:\Users\Admin\Desktop\fsdownload\out_dir_20240319\0_7.tif"
            # filepath4 = r"C:\Users\Admin\Desktop\fsdownload\out_dir_20240319\0_8.tif"
            # filepath5 = r"C:\Users\Admin\Desktop\fsdownload\out_dir_20240319\0_9.tif"
            _, _, im_data2, _, _, _ = read_img(os.path.join(image_floder, vlaue))
            # if im_data2.shape == (3, 63, 256):
            data_dict[i].append(im_data2)
        data_list.append(data_dict[i])
    # maxshape = dict()
    #
    # for i in data_list:
    #     tempshape = i.shape
    #     if not tempshape in maxshape.keys():
    #         maxshape[tempshape] = 0
    #     else:
    #         maxshape[tempshape] += 1
    imdatalist = list()
    ### 将数据进行横向合并
    number =False
    for zong in data_dict:
        if len(data_dict[zong]) != 0:
            try:
                im_data = np.concatenate(data_dict[zong], axis=2)
                number = True
            except Exception:
                im_data = np.concatenate(data_dict[zong], axis=1)
                number = False
            imdatalist.append(im_data)
    c = 0
    ## 将数据进行纵向合并
    if number:
        im_data = np.concatenate(imdatalist, axis=1)
    else:
        im_data = np.concatenate(imdatalist, axis=0)
    im_data = im_data
    # im_proj, im_geotrans, im_data1, im_width, im_height, im_Band = read_img(filepath1)
    # _, _, im_data2, _, _, _ = read_img(filepath2)
    # _, _, im_data3, _, _, _ = read_img(filepath3)
    # _, _, im_data4, _, _, _ = read_img(filepath4)
    # _, _, im_data5, _, _, _ = read_img(filepath5)
    print(f"im_data.shape :{im_data.shape}")
    # try:
    #     im_data = np.concatenate((im_data1, im_data2, im_data3, im_data4, im_data5), axis=2)
    # except:
    #     im_data = np.concatenate((im_data1, im_data2, im_data3, im_data4, im_data5), axis=1)

    geotrans = setGeotrans(im_geotrans, im_data.shape[0], im_data.shape[1])
    write_img(outtifpath, im_proj, geotrans, im_data)
    return outtifpath


def new_mergetotif(image_folder, output_path, hang, lie):
    from PIL import Image

    # 定义存放小块图片的文件夹路径
    # image_folder = "path/to/your/small_images_folder/"
    # 获取文件夹内所有小块图片的文件名列表
    image_files = [os.path.join(image_folder, f) for f in os.listdir(image_folder) if
                   f.endswith(('.tif'))]

    # 假设小块图片是正方形，获取其边长，若不是正方形需分别获取宽度和高度并相应调整逻辑
    square_size = Image.open(image_files[0]).size[0]
    # 假设这里是按5行5列拼接（可根据实际情况调整行列数量）
    num_rows = hang
    num_cols = lie
    # 计算拼接后大图片的总宽度和总高度
    total_width = num_cols * square_size
    total_height = num_rows * square_size

    # 创建新的空白图片用于拼接
    new_image = Image.new('RGB', (total_width, total_height))

    # 按行列顺序逐个将小块图片粘贴到新图片上
    for files in image_files:
    # for row in range(num_rows):
    #     for col in range(num_cols):
    #         index = row * num_cols + col
            # if index < len(image_files):
        img = Image.open(files)
        row = int(os.path.basename(files)[:-4].split("_")[0])
        col = int(os.path.basename(files)[:-4].split("_")[1])
        x_offset = col * square_size
        y_offset = row * square_size
        new_image.paste(img, (x_offset, y_offset))
    # 保存拼接后的大图片
    new_image.save(output_path)

if __name__ == '__main__':
    # filepathdir = fr'C:\Users\Admin\Desktop\fsdownload\test_20240319'
    outtifpath = fr'test_7.tif'
    tifdir = fr'D:\2023_QY_RS\Code\Python\Aerospace_academy\Process_SEA_EA\inputdata\result\VGT_NDVI_GF2_MSI_10M_1736243483_000000_TIME\[]\img_out'
    hang = 2
    lie = 2
    # mergetotif(outtifpath, tifdir,hang,lie)
    new_mergetotif(tifdir, 'new_mergetotif.tif',hang,lie)