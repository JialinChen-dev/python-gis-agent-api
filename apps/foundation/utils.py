"""foundation 通用小工具（供 api/agent/services 各层复用）。"""
import re
from pathlib import Path

from django.conf import settings


def sanitize_filename(name: str) -> str:
    """净化文件名：去除路径、空字节、危险字符，限制长度。"""
    name = Path(name).name
    name = name.replace("\x00", "")
    name = re.sub(r"[^\w\.\-]", "_", name)
    name = name.strip(".")
    max_len = getattr(settings, "MAX_FILENAME_LENGTH", 200)
    stem = Path(name).stem[:max_len]
    ext = Path(name).suffix
    return f"{stem}{ext}"
