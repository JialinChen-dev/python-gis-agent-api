#!/usr/bin/env python
import os
import sys
from dotenv import load_dotenv

# override=True：.env 作为项目配置真源始终生效。否则若环境已存在空的 LLM_BASE_URL /
# LLM_API_KEY（如 prior shell/IDE/Docker 入口 export 为空），load_dotenv 默认 override=False
# 不会覆盖，导致 settings.LLM_BASE_URL 为空 → 外部 LLM 报「未配置」（见 issue）。
load_dotenv(override=True)


def main():
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
    try:
        from django.core.management import execute_from_command_line
    except ImportError as exc:
        raise ImportError("Couldn't import Django.") from exc
    execute_from_command_line(sys.argv)


if __name__ == "__main__":
    main()
