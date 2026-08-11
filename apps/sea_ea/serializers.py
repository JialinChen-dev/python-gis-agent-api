from apps.core.serializers import BaseProcessSerializer


class SeaEaProcessSerializer(BaseProcessSerializer):
    allowed_extensions = [".tif", ".tiff"]
    max_upload_size_mb = 2048
