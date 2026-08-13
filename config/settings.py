import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "dev-secret-key-change-in-production")
DEBUG = os.environ.get("DJANGO_DEBUG", "True") == "True"
ALLOWED_HOSTS = os.environ.get("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1").split(",")

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.gis",
    "rest_framework",

    "corsheaders",
    "apps.core.apps.CoreConfig",
    "apps.atmos_trace.apps.AtmosTraceConfig",
    "apps.black_water.apps.BlackWaterConfig",
    "apps.clip_connectfunc.apps.ClipConnectfuncConfig",
    "apps.est_ph.apps.EstPhConfig",
    "apps.forest_land_optics.apps.ForestLandOpticsConfig",
    "apps.leg_ena.apps.LegEnaConfig",
    "apps.leg_occupy_land.apps.LegOccupyLandConfig",
    "apps.leg_tsm.apps.LegTsmConfig",
    "apps.sea_ea.apps.SeaEaConfig",
    "apps.vgt_des.apps.VgtDesConfig",
    "apps.water_auto.apps.WaterAutoConfig",
    "apps.llm.apps.LlmConfig",
    "apps.imagery.apps.ImageryConfig",
]

MIDDLEWARE = [
    "corsheaders.middleware.CorsMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.mysql",
        "NAME": os.environ.get("MYSQL_NAME", "rsdb"),
        "HOST": os.environ.get("MYSQL_HOST", "localhost"),
        "PORT": int(os.environ.get("MYSQL_PORT", "3306")),
        "USER": os.environ.get("MYSQL_USER", "root"),
        "PASSWORD": os.environ.get("MYSQL_PASSWORD", ""),
        "OPTIONS": {"charset": "utf8mb4"},
    },
    "spatial": {
        "ENGINE": "django.contrib.gis.db.backends.postgis",
        "NAME": os.environ.get("PG_NAME", "spatial_db"),
        "HOST": os.environ.get("PG_HOST", "localhost"),
        "PORT": int(os.environ.get("PG_PORT", "5432")),
        "USER": os.environ.get("PG_USER", "postgres"),
        "PASSWORD": os.environ.get("PG_PASSWORD", ""),
    },
    "forest_land_optics": {
        "ENGINE": "django.contrib.gis.db.backends.postgis",
        "NAME": os.environ.get("FOREST_LAND_OPTICS_DB_NAME", "gj2"),
        "HOST": os.environ.get("FOREST_LAND_OPTICS_DB_HOST", "117.50.164.132"),
        "PORT": int(os.environ.get("FOREST_LAND_OPTICS_DB_PORT", "5433")),
        "USER": os.environ.get("FOREST_LAND_OPTICS_DB_USER", "postgres"),
        "PASSWORD": os.environ.get("FOREST_LAND_OPTICS_DB_PASSWORD", "zkyaircas728"),
    },
}

DATABASE_ROUTERS = ["config.db_router.SpatialRouter"]

AUTH_PASSWORD_VALIDATORS = []

LANGUAGE_CODE = "zh-hans"
TIME_ZONE = "Asia/Shanghai"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "static"

MEDIA_URL = "media/"
MEDIA_ROOT = os.environ.get("MEDIA_ROOT", str(BASE_DIR / "media"))

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

CORS_ALLOW_ALL_ORIGINS = os.environ.get("CORS_ALLOW_ALL", "True") == "True"
CORS_ALLOWED_ORIGINS = os.environ.get("CORS_ALLOWED_ORIGINS", "").split(",") if os.environ.get("CORS_ALLOWED_ORIGINS") else []

REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": [],
    "DEFAULT_PERMISSION_CLASSES": [
        "rest_framework.permissions.AllowAny",
    ],
    "DEFAULT_RENDERER_CLASSES": [
        "rest_framework.renderers.JSONRenderer",
    ],
    "EXCEPTION_HANDLER": "apps.core.exceptions.core_exception_handler",
    "UNAUTHENTICATED_USER": None,
    "DEFAULT_PAGINATION_CLASS": "apps.core.pagination.StandardPagination",
    "PAGE_SIZE": 20,
}

# Redis 默认用 127.0.0.1 而非 localhost：Windows 上 localhost 先尝试 IPv6（::1）被拒后
# 需等待超时回退 IPv4，每次新建连接白白损耗 ~2s；127.0.0.1 直连 IPv4 秒连。
# Docker 部署由 .env 覆盖为 redis://redis:6379/0，不受影响。
CELERY_BROKER_URL = os.environ.get("CELERY_BROKER_URL", "redis://127.0.0.1:6379/0")
CELERY_RESULT_BACKEND = os.environ.get("CELERY_RESULT_BACKEND", "redis://127.0.0.1:6379/1")
CELERY_ACCEPT_CONTENT = ["json"]
CELERY_TASK_SERIALIZER = "json"
CELERY_RESULT_SERIALIZER = "json"
CELERY_TIMEZONE = "Asia/Shanghai"
CELERY_TASK_DEFAULT_RETRY_DELAY = 30
CELERY_TASK_MAX_RETRIES = 3
CELERY_TASK_TRACK_STARTED = True
# 任务超时：solo pool 串行执行，过长超时会让单个卡死任务阻塞整个 worker 数小时。
# 收敛到 15 分钟软超时 / 30 分钟硬超时，病态任务快速失败而非"进程卡死"。
CELERY_TASK_SOFT_TIME_LIMIT = 900
CELERY_TASK_TIME_LIMIT = 1800

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "verbose": {
            "format": "{levelname} {asctime} {module} {message}",
            "style": "{",
        },
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "verbose",
        },
    },
    "root": {
        "handlers": ["console"],
        "level": os.environ.get("LOG_LEVEL", "INFO"),
    },
}

# Temp file settings
TEMP_TTL_MINUTES = int(os.environ.get("TEMP_TTL_MINUTES", "1440"))
MAX_UPLOAD_SIZE_MB = int(os.environ.get("MAX_UPLOAD_SIZE_MB", "2048"))

# forest_land_optics settings
FOREST_LAND_OPTICS_MASK_SHP = os.environ.get(
    "FOREST_LAND_OPTICS_MASK_SHP",
    "/mnt/srcdata/model_data/ForestLand_Optics/fzdata/Mask_Shapefile.shp",
)
FOREST_LAND_OPTICS_ROI_SHP = os.environ.get(
    "FOREST_LAND_OPTICS_ROI_SHP",
    "/mnt/srcdata/model_data/ForestLand_Optics/pengze1.shp",
)

# === 阶段一：大模型智能输入解析（apps.llm）===
# OpenAI 兼容接口（公网 API 开发期；后续按红线#3 可切换本地 vLLM/Ollama，仅需改 base_url/model）
LLM_BASE_URL = os.environ.get("LLM_BASE_URL", "")
LLM_API_KEY = os.environ.get("LLM_API_KEY", "")
LLM_MODEL = os.environ.get("LLM_MODEL", "qwen-plus")
LLM_TIMEOUT = int(os.environ.get("LLM_TIMEOUT", "30"))
LLM_MAX_TOKENS = int(os.environ.get("LLM_MAX_TOKENS", "1024"))
# parse 接口失败时是否回灌校验错误重试一次
LLM_RETRY = os.environ.get("LLM_RETRY", "true").lower() == "true"
# 本地地名参照表开关（查表优先，避免模型猜地名）
LLM_GAZETTEER_ENABLED = os.environ.get("LLM_GAZETTEER_ENABLED", "true").lower() == "true"

# === 阶段一扩展：RAG 知识库问答（apps.llm.knowledge / classify）===
# 非参数检测类问题（项目内容/流程节点/当前进度）走知识库向量检索回答；
# embedding API 不可用时降级关键词检索，降级一律随响应告知用户（notices），绝不静默
LLM_RAG_ENABLED = os.environ.get("LLM_RAG_ENABLED", "true").lower() == "true"
LLM_EMBEDDING_MODEL = os.environ.get("LLM_EMBEDDING_MODEL", "text-embedding-v4")
# 留空时由 LLM_BASE_URL 推导 OpenAI 兼容 /embeddings 端点；key 留空时回退 LLM_API_KEY
LLM_EMBEDDING_URL = os.environ.get("LLM_EMBEDDING_URL", "")
LLM_EMBEDDING_API_KEY = os.environ.get("LLM_EMBEDDING_API_KEY", "")
LLM_RAG_TOP_K = int(os.environ.get("LLM_RAG_TOP_K", "4"))
LLM_RAG_KB_DIR = os.environ.get("LLM_RAG_KB_DIR", str(BASE_DIR / "docs"))

# === 阶段一扩展：对话记忆（apps.llm.context / summarize）===
# 短期记忆 = 上下文滑动窗口：窗口占用达到 SUMMARY_RATIO 时自动摘要最早消息
LLM_CONTEXT_MAX_TOKENS = int(os.environ.get("LLM_CONTEXT_MAX_TOKENS", "20000"))
LLM_CONTEXT_SUMMARY_RATIO = float(os.environ.get("LLM_CONTEXT_SUMMARY_RATIO", "0.5"))
LLM_CONTEXT_CHUNK_TOKENS = int(os.environ.get("LLM_CONTEXT_CHUNK_TOKENS", "4000"))
LLM_CONTEXT_RESERVE = int(os.environ.get("LLM_CONTEXT_RESERVE", "2048"))
LLM_CONTEXT_SUMMARY_MAX_TOKENS = int(os.environ.get("LLM_CONTEXT_SUMMARY_MAX_TOKENS", "512"))
# token 估算启发式：CJK 每字约 factor 个 token，其余按 /divisor
LLM_TOKEN_CJK_FACTOR = float(os.environ.get("LLM_TOKEN_CJK_FACTOR", "0.6"))
LLM_TOKEN_LATIN_DIVISOR = float(os.environ.get("LLM_TOKEN_LATIN_DIVISOR", "4"))

# === 阶段零：数据质量预检 + 智能大气校正选型（apps.llm.vision / rules / atmos / recommend）===
# 视觉 VLM（DashScope compatible-mode 多模态；方案 6.7.2 V1 档 qwen3-vl-flash）
LLM_VISION_MODEL = os.environ.get("LLM_VISION_MODEL", "qwen3-vl-flash")
LLM_VISION_TIMEOUT = int(os.environ.get("LLM_VISION_TIMEOUT", "30"))
LLM_VISION_MAX_TOKENS = int(os.environ.get("LLM_VISION_MAX_TOKENS", "512"))
# 视觉链路独立 key/base_url（用户要求：VLM key 与 LLM 分开）；未设时回退 LLM_API_KEY/LLM_BASE_URL
LLM_VISION_API_KEY = os.environ.get("LLM_VISION_API_KEY", "")
LLM_VISION_BASE_URL = os.environ.get("LLM_VISION_BASE_URL", "")
# 预检判定阈值：云量 > 阈值 → reject + 推荐替代影像（方案 P0_A2 默认 60%）；条带评分 >= 阈值 → pass_with_flag
PRECHECK_CLOUD_THRESHOLD = float(os.environ.get("PRECHECK_CLOUD_THRESHOLD", "60"))
PRECHECK_STRIPE_THRESHOLD = float(os.environ.get("PRECHECK_STRIPE_THRESHOLD", "50"))
# 缩略图边长上限（红线#3：仅 ≤512px JPEG 上传公网，不可还原原始地物细节）
PRECHECK_MAX_IMAGE_SIDE = int(os.environ.get("PRECHECK_MAX_IMAGE_SIDE", "512"))
# 替代影像推荐改走影像目录数据库（apps.imagery，PostGIS），无外部检索配置项

# === 阶段一扩展：VLM bbox 精细修正（apps.llm.bbox_agent）===
# 红线#3 修订（用户确认）：本路径允许将**完整分辨率渲染图**上传公网 VLM API，
# 供 VLM 主导做 bbox 精细划分；原始 TIF 二进制因接口格式限制仍不直接外发
# （image_url 仅接受 jpeg/png，渲染后发送）。PRECHECK_MAX_IMAGE_SIDE 仍为预检路径独立旋钮。
BBOX_REFINE_ENABLED = os.environ.get("BBOX_REFINE_ENABLED", "true").lower() in ("1", "true", "yes")
BBOX_REFINE_MAX_STEPS = int(os.environ.get("BBOX_REFINE_MAX_STEPS", "4"))
# 渲染图边长上限（可调至 API 上限；控 token 成本）
BBOX_REFINE_MAX_RENDER_SIDE = int(os.environ.get("BBOX_REFINE_MAX_RENDER_SIDE", "2048"))
# 本机 measure_feature 测量时裁剪边长上限（像素级精修，全在本机）
BBOX_REFINE_MEASURE_MAX_SIDE = int(os.environ.get("BBOX_REFINE_MEASURE_MAX_SIDE", "2048"))
# 推理缓存 TTL（红线#3b：bbox:refine:{tif_hash}:{bbox_hash}）
BBOX_REFINE_CACHE_TTL = int(os.environ.get("BBOX_REFINE_CACHE_TTL", "3600"))

# === 阶段一扩展：参照矢量面精修（apps.llm.bbox_agent.refine_vector）===
# 算法计算前的参照矢量面（s_features/common_user_vectors）由 VLM 判断漏加/多余并
# 增删（几何由本机 measure_feature_region 生成）；bbox 仅做本地轻量判断，不做 VLM 像素精修。
VECTOR_REFINE_ENABLED = os.environ.get("VECTOR_REFINE_ENABLED", "true").lower() in ("1", "true", "yes")
VECTOR_REFINE_MAX_STEPS = int(os.environ.get("VECTOR_REFINE_MAX_STEPS", "4"))
VECTOR_REFINE_MAX_RENDER_SIDE = int(os.environ.get("VECTOR_REFINE_MAX_RENDER_SIDE", "2048"))
VECTOR_REFINE_CACHE_TTL = int(os.environ.get("VECTOR_REFINE_CACHE_TTL", "3600"))

# water_auto settings
WATER_AUTO_WATERBODY_PATH = os.environ.get(
    "WATER_AUTO_WATERBODY_PATH",
    "/mnt/srcdata/课题二测试数据/水生态破坏/大范围/五参数/waterbody.tif",
)
WATER_AUTO_HAB_SHP_PATH = os.environ.get(
    "WATER_AUTO_HAB_SHP_PATH",
    "/mnt/srcdata/model_data/Water_Auto/shuihua/zsz/HAB_visual.shp",
)
WATER_AUTO_ACCURACY_DATA_DIR = os.environ.get(
    "WATER_AUTO_ACCURACY_DATA_DIR",
    "/mnt/srcdata",
)
# 水体掩膜栅格化：True=所有与矢量相交的边界像元置 1（更保守，细水体不丢，默认与原实现一致）；
# False=仅像元中心落在矢量内的像元置 1（更精确但细水体可能漏判）。如需更高精度可设 WATER_AUTO_MASK_ALL_TOUCHED=false。
WATER_AUTO_MASK_ALL_TOUCHED = os.environ.get("WATER_AUTO_MASK_ALL_TOUCHED", "true").lower() == "true"

# Override with local settings if present (for development)
try:
    from .settings_local import *  # noqa
except ImportError:
    pass
