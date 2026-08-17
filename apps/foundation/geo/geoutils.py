from django.contrib.gis.geos import Polygon


class GeoMixin:
    @staticmethod
    def bbox_to_polygon(bbox_str):
        if not bbox_str:
            return None
        parts = [float(x.strip()) for x in bbox_str.split(",")]
        if len(parts) != 4:
            return None
        min_lon, min_lat, max_lon, max_lat = parts
        return Polygon.from_bbox((min_lon, min_lat, max_lon, max_lat))
