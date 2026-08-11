import json
import geopandas as gpd
from shapely.geometry import Point
# json_path = fr"F:/20240110/result/testdemo2113.json"


def from_json_to_shp(json_path):
    # 读取 JSON 文件
    with open(json_path, "r") as file:
        data = json.load(file)
    # 创建一个包含点信息的列表
    data_list = []
    # 创建一个集合来存储已经添加的点
    point_set = set()
    # 循环遍历 JSON 数据
    for item in data:
        img_name = item["img_name"]
        farming_data = item.get("farming_data", [])
        for farming_item in farming_data:
            # 处理渔网类型的数据
            farming_coordinates = farming_item.get("farming_coordinates", [])
            farming_area = farming_item.get("farming_area", "").split(",")
            farming_type = farming_item.get("farming_type")
            for i, coordinates in enumerate(farming_coordinates):
                if isinstance(coordinates, dict):
                    point = Point(coordinates["longitude"], coordinates["latitude"])
                else:
                    raise ValueError(
                        f"Expected 'farming_coordinates' to be a dictionary, but found {type(coordinates).__name__}")
                # 检查点是否已经存在
                if point in point_set:
                    continue
                area_value = farming_area[i] if i < len(farming_area) else None
                data_list.append(
                    {
                        "id": len(data_list) + 1,
                        "img_name": img_name,
                        "type": farming_type,
                        "longitude": coordinates["longitude"] if isinstance(coordinates, dict) else None,
                        "latitude": coordinates["latitude"] if isinstance(coordinates, dict) else None,
                        "area": area_value,
                        "geometry": point,
                    }
                )
                # 将点添加到集合中
                point_set.add(point)
    print("含有信息的图片数目", len(data))
    print("渔网坐标点数目:", len(data_list))

    # 将数据列表转换为 GeoDataFrame
    gdf = gpd.GeoDataFrame(data_list)

    # 设置坐标系为WGS84
    gdf.crs = "EPSG:4326"
    shp_path = json_path.replace("_temp.json", ".shp")
    # 将 GeoDataFrame 保存为 Shapefile
    gdf.to_file(shp_path)
    return shp_path

# shp_path = from_json_to_shp(json_path)