from apps.api.v1.common.serializers import BaseProcessSerializer


class SeaEaProcessSerializer(BaseProcessSerializer):
    allowed_extensions = [".tif", ".tiff"]
    max_upload_size_mb = 2048
