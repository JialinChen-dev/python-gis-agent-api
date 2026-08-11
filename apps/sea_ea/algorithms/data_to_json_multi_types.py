import os
import json
import cv2
from osgeo import gdal
import time
#版本简介：设置了颜色列表，实现多类别信息转换
class_colors = [(128, 0, 0), (0, 128, 0), (128, 128, 0), (0, 0, 128), (128, 0, 128), (0, 128, 128),
                (128, 128, 128), (64, 0, 0), (192, 0, 0), (64, 128, 0), (192, 128, 0), (64, 0, 128), (192, 0, 128),
                (64, 128, 128), (192, 128, 128), (0, 64, 0), (128, 64, 0), (0, 192, 0), (128, 192, 0), (0, 64, 128),
                (128, 64, 12)]
class_colors = [(color[2], color[1], color[0]) for color in class_colors]
# type1：矩形网箱、红色，type2：圆形网箱、绿色，type3：浮筏、黄色
class_labels = ["type1", "type2", "type3", "type4", "type5", "type6",
                "type7", "type8", "type9", "type10", "type11", "type12",
                "type13", "type14", "type15", "type16", "type17", "type18",
                "type19", "type20", "type21"]


def get_color_type(color):
    for index, class_color in enumerate(class_colors):
        if color == class_color:
            return class_labels[index]
    return None


def data_json(intput_dir, image_names, x_values, y_values, x_dpi_values, y_dpi_values, class_colors, class_labels, jsonpath):
    #path = r"G:\mask"
    path = intput_dir
    filename = os.listdir(path)
    allNum = len(filename)
    print("mask图片数目：", allNum)
    print("原影像图片数目:", len(image_names))
    print("读取剪裁后图片的地理信息，生成对应的json文件")
    result = []
    for index, (img_name, x, y, x_dpi, y_dpi) in enumerate(zip(image_names, x_values, y_values, x_dpi_values, y_dpi_values)):
        img_path = os.path.join(path, img_name)
        img = cv2.imread(img_path)
        categories = []
        for color, label in zip(class_colors, class_labels):
            mask = cv2.inRange(img, color, color)
            output, labels, stats, centers = cv2.connectedComponentsWithStats(mask, connectivity=8)
            if output > 1:
                category_num = output - 1
                list_coordinate_x = []
                list_coordinate_y = []
                for i in centers[1:]:
                    tuple_val = tuple(i)
                    x_val = tuple_val[0]
                    y_val = tuple_val[1]
                    Xp = x + x_val * x_dpi
                    Yp = y + y_val * y_dpi
                    list_coordinate_x.append(Xp)
                    list_coordinate_y.append(Yp)
                list_Area = []
                for i in stats[1:, -1]:
                    list_Area.append(int(0.74 * 0.74 * i))
                    area = ",".join(map(str, list_Area))
                category = {
                    "farming_type": label,
                    "farming_num": category_num,
                    "farming_area": area,
                    "farming_longitude": list_coordinate_x,
                    "farming_latitude": list_coordinate_y,
                }
                categories.append(category)
                text = {
                    "img_name": img_name,
                    "img_width": img.shape[1],
                    "img_height": img.shape[0],
                    "farming_data": categories
                }
                result.append(text)
    with open(fr"{jsonpath}", "w", encoding='utf-8') as f:
        json.dump(result, f, indent=2)


def marge_coordinates(jsonpath):
    print("读取json文件，将json文件解析为字典列表")
    # 读取 demo.json 文件并解析为一个包含字典的列表
    with open(fr"{jsonpath}", "r") as file:
        data = json.load(file)
    # 遍历列表中的每个字典
    for item in data:
        farming_data = item.get("farming_data", [])
        for farming_item in farming_data:
            farming_coordinates = []
            longitude_list = farming_item.get("farming_longitude", [])
            latitude_list = farming_item.get("farming_latitude", [])
            for x, y in zip(longitude_list, latitude_list):
                coordinates = {"longitude": x, "latitude": y}
                farming_coordinates.append(coordinates)
            if farming_coordinates:
                farming_item["farming_coordinates"] = farming_coordinates
            if "farming_longitude" in farming_item:
                del farming_item["farming_longitude"]
            if "farming_latitude" in farming_item:
                del farming_item["farming_latitude"]
    # 将修改后的数据保存回 demo.json 文件
    with open(fr"{jsonpath}", "w") as file:
        json.dump(data, file, indent=4)
    print("json文件解析完成")


def convert_to_tuple(obj):
    if isinstance(obj, list):
        return tuple(convert_to_tuple(item) for item in obj)
    elif isinstance(obj, dict):
        return tuple((key, convert_to_tuple(value)) for key, value in obj.items())
    else:
        return obj


def delete_same_object(jsonpath):
    with open(fr"{jsonpath}", "r") as file:
        data = json.load(file)

    # 创建一个集合用于存储已经出现过的对象
    seen_objects = set()

    # 遍历数据并删除重复的对象
    unique_data = []
    for item in data:
        # 将每个对象转换为可哈希的元组以进行比较
        item_tuple = convert_to_tuple(item)

        # 如果对象已经出现过，则跳过
        if item_tuple in seen_objects:
            continue

        # 将对象添加到已出现对象的集合中
        seen_objects.add(item_tuple)

        # 将唯一的对象添加到新的列表中
        unique_data.append(item)

    # 将修改后的数据保存回 demo.json 文件
    with open(fr"{jsonpath}", "w") as file:
        json.dump(unique_data, file, indent=4)

# 系统路径
# path = r"/mnt/srcdata/SEA_EA/Crop_tif"


# 测试路径
def get_Cilpgeo(Clip_path):
    path = Clip_path
    filename = os.listdir(path)
    img_nameList = []
    xList = []
    yList = []
    x_dpiList = []
    y_dpiList = []
    for img in filename:
        if img.endswith('tif'):
            img_path = os.path.join(path, img)
            ds = gdal.Open(img_path)
            geotransform = ds.GetGeoTransform()
            # 获取左上角像素的地理坐标、水平分辨率、垂直分辨率
            x_o = geotransform[0]
            y_o = geotransform[3]
            dpi_x = geotransform[1]
            dpi_y = geotransform[5]
            img_name = os.path.splitext(img)[0]
            img_extension = os.path.splitext(img)[1]
            # 将后缀名附加到img_name中
            img_name_with_extension = img_name + img_extension
            img_nameList.append(img_name_with_extension)
            xList.append(x_o)
            yList.append(y_o)
            x_dpiList.append(dpi_x)
            y_dpiList.append(dpi_y)
    return img_nameList, xList, yList, x_dpiList, y_dpiList


def get_json(json_path,img_out,Clip_path):
    path = img_out
    img_nameList, xList, yList, x_dpiList, y_dpiList = get_Cilpgeo(Clip_path)
    data_json(path, img_nameList, xList, yList, x_dpiList, y_dpiList, class_colors, class_labels, json_path)
    marge_coordinates(json_path)
    delete_same_object(json_path)


if __name__ == '__main__':
    json_path = fr"F:\20240110\result\testdemo2113.json"
    path = r"F:\20240110\img_out"
    Clip_path = fr"F:\20240110\img_Clip"
    get_json(json_path, img_out=path,Clip_path=Clip_path)
