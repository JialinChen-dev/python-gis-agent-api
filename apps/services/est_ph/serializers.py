from rest_framework import serializers
from apps.api.v1.common.serializers import BaseProcessSerializer


class EstPhProcessSerializer(BaseProcessSerializer):
    min_files = 2
    allowed_extensions = [".tif", ".tiff"]
    max_upload_size_mb = 2048

    def validate_input_files(self, files):
        files = super().validate_input_files(files)
        if len(files) < self.min_files:
            raise serializers.ValidationError(
                f"土壤 pH 估算需要至少 {self.min_files} 个时相的 Sentinel-2 影像"
            )
        return files
