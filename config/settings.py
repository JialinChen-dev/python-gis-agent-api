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
    "apps.foundation.apps.CoreConfig",
    "apps.services.atmos_trace.apps.AtmosTraceConfig",
    "apps.services.black_water.apps.BlackWaterConfig",
    "apps.services.clip_connectfunc.apps.ClipConnectfuncConfig",
    "apps.services.est_ph.apps.EstPhConfig",
    "apps.services.forest_land_optics.apps.ForestLandOpticsConfig",
    "apps.services.leg_ena.apps.LegEnaConfig",
    "apps.services.leg_occupy_land.apps.LegOccupyLandConfig",
    "apps.services.leg_tsm.apps.LegTsmConfig",
    "apps.services.sea_ea.apps.SeaEaConfig",
    "apps.services.vgt_des.apps.VgtDesConfig",
    "apps.services.water_auto.apps.WaterAutoConfig",
    "apps.agent.apps.LlmConfig",
    "apps.services.catalog.apps.ImageryConfig",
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
    "EXCEPTION_HANDLER": "apps.api.v1.common.exceptions.core_exception_handler",
    "UNAUTHENTICATED_USER": None,
    "DEFAULT_PAGINATION_CLASS": "apps.api.v1.common.pagination.StandardPagination",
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
# 公网 LLM/Https 请求超时/瞬时抖动的自动重试次数（0=不重试）。orchestrate/lead_decide 等
# 重上下文 agentic 调用常触发 dashscope Read timed out，重试可显著降低降级到 parse 的概率。
LLM_TIMEOUT_RETRIES = int(os.environ.get("LLM_TIMEOUT_RETRIES", "2"))
# parse 接口失败时是否回灌校验错误重试一次
LLM_RETRY = os.environ.get("LLM_RETRY", "true").lower() == "true"
# 文本链路对 qwen 系列关闭思考模式（enable_thinking=false）：qwen3 系列默认思考会输出
# reasoning_content 抢占 max_tokens 预算、单次调用耗时翻倍；与视觉链路 LLM_VISION_DISABLE_THINKING 对齐。
# 非 qwen 模型（本地 vLLM/其它兼容服务）不注入，避免未知字段报错。
LLM_DISABLE_THINKING = os.environ.get("LLM_DISABLE_THINKING", "true").lower() == "true"
# 本地地名参照表开关（查表优先，避免模型猜地名）
LLM_GAZETTEER_ENABLED = os.environ.get("LLM_GAZETTEER_ENABLED", "true").lower() == "true"

# === 阶段一扩展：参照字典候选（apps.foundation.geo.ref_vector）===
# LLM 传参 province/area_name 必须取自 PostGIS 参照库（common_user_vectors）实际存在的值，
# 三层防线：schema 枚举注入 → validate 归一化兜底 → lookup_ref_region 工具；DB 不可用时全部优雅降级
REF_DICT_ENABLED = os.environ.get("REF_DICT_ENABLED", "true").lower() == "true"
# 候选查询结果缓存 TTL（秒）；参照数据变更后最长该时长生效
REF_DICT_CACHE_TTL = int(os.environ.get("REF_DICT_CACHE_TTL", "3600"))
# schema 枚举条数上限（防 prompt 膨胀）；超出截断并提示用 lookup_ref_region 检索
REF_DICT_MAX_ENUM = int(os.environ.get("REF_DICT_MAX_ENUM", "30"))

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
LLM_VISION_MAX_TOKENS = int(os.environ.get("LLM_VISION_MAX_TOKENS", "2048"))
# 视觉链路独立 key/base_url（用户要求：VLM key 与 LLM 分开）；未设时回退 LLM_API_KEY/LLM_BASE_URL
LLM_VISION_API_KEY = os.environ.get("LLM_VISION_API_KEY", "")
LLM_VISION_BASE_URL = os.environ.get("LLM_VISION_BASE_URL", "")
# 关闭 qwen 系列思维链：DashScope compatible-mode 支持顶层 enable_thinking=false，避免
# reasoning_content 抢占 max_tokens 预算导致工具调用截断/未生成；非 qwen 模型不注入（见 vision.py）
LLM_VISION_DISABLE_THINKING = os.environ.get("LLM_VISION_DISABLE_THINKING", "true").lower() in ("1", "true", "yes")
# 预检判定阈值：云量 > 阈值 → reject + 推荐替代影像（方案 P0_A2 默认 60%）；条带评分 >= 阈值 → pass_with_flag
PRECHECK_CLOUD_THRESHOLD = float(os.environ.get("PRECHECK_CLOUD_THRESHOLD", "60"))
PRECHECK_STRIPE_THRESHOLD = float(os.environ.get("PRECHECK_STRIPE_THRESHOLD", "50"))
# 缩略图边长上限（红线#3：仅 ≤512px JPEG 上传公网，不可还原原始地物细节）
PRECHECK_MAX_IMAGE_SIDE = int(os.environ.get("PRECHECK_MAX_IMAGE_SIDE", "512"))
# 替代影像推荐改走影像目录数据库（apps.imagery，PostGIS），无外部检索配置项

# === 阶段一扩展：参照矢量面精修（apps.llm.bbox_agent.refine_vector）===
# （bbox 像素精修的旧配置 BBOX_REFINE_* 已随 refine_bbox 死代码一并移除）
# 算法计算前的参照矢量面（s_features/common_user_vectors）由 VLM 判断漏加/多余并
# 增删（几何由本机 measure_feature_region 生成）；bbox 仅做本地轻量判断，不做 VLM 像素精修。
VECTOR_REFINE_ENABLED = os.environ.get("VECTOR_REFINE_ENABLED", "true").lower() in ("1", "true", "yes")
# 精修路径独立模型：预检用 qwen3-vl-flash（便宜），精修用更强的 qwen3-vl-plus（看图+多轮工具推理更可靠）。
# 探针结论：qwen-vl-max 会把工具调用当成文本返回（正是「未提交 finalize_polygon」病源），禁用。
VECTOR_REFINE_MODEL = os.environ.get("VECTOR_REFINE_MODEL", "qwen3-vl-plus")
# 强制每轮必须调工具（provider 支持 required；qwen-vl-max 除外）。仅保证"必调工具"，不保证调 finalize——
# 末轮由 bbox_agent 用指定 finalize_polygon 的 tool_choice 兜底收敛。
VECTOR_REFINE_FORCE_TOOL_CHOICE = os.environ.get("VECTOR_REFINE_FORCE_TOOL_CHOICE", "required")
# 精修路径独立 token 预算（tool call 的 arguments + 每轮回灌摘要需要更多；预检不受影响）
VECTOR_REFINE_MAX_TOKENS = int(os.environ.get("VECTOR_REFINE_MAX_TOKENS", "4096"))
VECTOR_REFINE_MAX_STEPS = int(os.environ.get("VECTOR_REFINE_MAX_STEPS", "10"))
VECTOR_REFINE_MAX_RENDER_SIDE = int(os.environ.get("VECTOR_REFINE_MAX_RENDER_SIDE", "2048"))
VECTOR_REFINE_CACHE_TTL = int(os.environ.get("VECTOR_REFINE_CACHE_TTL", "3600"))
# 前端确认弹窗/节点的 影像+红面叠加 预览图边长（orig_render/refined_render 单独渲染，
# 区别于 VLM 输入用的 MAX_RENDER_SIDE=2048，控制响应体积；越大越清晰但 base64 越大）
VECTOR_REFINE_PREVIEW_SIDE = int(os.environ.get("VECTOR_REFINE_PREVIEW_SIDE", "1024"))
# 勾画几何拓扑净化阈值（_component_geojson 单一出口 + 勾画循环收尾统一应用）：
# 面积小于 min_area_deg2 的碎斑丢弃；面积/最小外接矩形比低于 max_sliver_ratio 的尖刺丢弃。
VECTOR_CLEAN_MIN_AREA_DEG2 = float(os.environ.get("VECTOR_CLEAN_MIN_AREA_DEG2", "1e-9"))
VECTOR_CLEAN_MAX_SLIVER_RATIO = float(os.environ.get("VECTOR_CLEAN_MAX_SLIVER_RATIO", "0.02"))
# === Q2 独立 VLM 勾画合规判定（outline_judge，视觉判、Lead 决定，Q2 方案）===
# 勾画面（精修后、建任务前）跑一次 VLM 判定 verdict∈{conform,miss_target,overdraw,empty}；
# miss/overdraw/empty 在预算内自动带反馈重精修一次；仍不合格 → 人类确认门 + 降级 notice。
# 任何失败/未启用 → degraded:true，调用方回退既有人类确认门（业务红线：降级须用户同意）。
OUTLINE_JUDGE_ENABLED = os.environ.get("OUTLINE_JUDGE_ENABLED", "true").lower() == "true"
OUTLINE_JUDGE_MODEL = os.environ.get("OUTLINE_JUDGE_MODEL", "")  # 空 → 回退 REVIEW_MODEL→LLM_VISION_MODEL
OUTLINE_JUDGE_MAX_SIDE = int(os.environ.get("OUTLINE_JUDGE_MAX_SIDE", "1024"))
OUTLINE_JUDGE_MAX_RETRY = int(os.environ.get("OUTLINE_JUDGE_MAX_RETRY", "1"))

# === Lead Agent 双循环编排（plan §8：计划循环 + 执行循环）===
# Lead 编排专用模型（计划描述/统一回复生成）；未设时回退 LLM_MODEL
AGENT_ORCHESTRATOR_MODEL = os.environ.get("AGENT_ORCHESTRATOR_MODEL", "") or LLM_MODEL
# 执行循环委派轮数上限（§8.5：只约束执行循环，计划循环由用户对话驱动）
AGENT_DELEGATE_MAX_ROUNDS = int(os.environ.get("AGENT_DELEGATE_MAX_ROUNDS", "3"))
# 计划是否必须用户确认后才执行子 agent（false = 计划生成后直接执行，供测试/调试）
AGENT_PLAN_REQUIRE_APPROVAL = os.environ.get("AGENT_PLAN_REQUIRE_APPROVAL", "true").lower() in ("1", "true", "yes")
# 确认点挂起超时（秒）：子 agent 挂起等用户答复，超时按拒绝处理走熔断路径
AGENT_CONFIRM_TIMEOUT = int(os.environ.get("AGENT_CONFIRM_TIMEOUT", "300"))
# R1 待确认流水线计划暂存 TTL（秒）：Lead 计划先行登记（planstate.py），超时未确认即过期
AGENT_PLAN_TTL = int(os.environ.get("AGENT_PLAN_TTL", "300"))

# === 阶段四：执行游标 + 并行委派（plan §8.8）===
# 并行委派 worker 上限（按子 agent 分组并发；当前单 agent 自动退化为串行）
AGENT_EXEC_MAX_WORKERS = int(os.environ.get("AGENT_EXEC_MAX_WORKERS", "4"))
# 执行游标 TTL（秒）：未经心跳续期即过期，等同新游标（半死执行允许接管）
AGENT_EXEC_TTL = int(os.environ.get("AGENT_EXEC_TTL", "30"))
# 心跳刷新周期（秒）：UI/挂起轮询按此续期活跃游标（建议 < TTL，保证活跃不被判死）
AGENT_EXEC_HEARTBEAT = int(os.environ.get("AGENT_EXEC_HEARTBEAT", "10"))
# 判死阈值（秒）：heartbeat 距今超过此值视为 stale，begin_exec 允许接管（含进程重启后半死游标）
AGENT_EXEC_STALE_SECONDS = int(os.environ.get("AGENT_EXEC_STALE_SECONDS", "60"))

# === Lead 主 Agent（决策-执行-感知主循环，plan §12，阶段七）===
# Lead 编排模型（主循环决策/收敛/统一回复）；未设时回退 AGENT_ORCHESTRATOR_MODEL/LLM_MODEL
LEAD_MODEL = os.environ.get("LEAD_MODEL", "") \
    or os.environ.get("AGENT_ORCHESTRATOR_MODEL", "") or LLM_MODEL
# 主循环最大轮数：达上限仍不收敛 → 强制结束 + 转人工（§12.6 防死循环）
LEAD_MAX_ROUNDS = int(os.environ.get("LEAD_MAX_ROUNDS", "3"))
# 参数审核门（§12.5）：llm_param 单轮提取 → Lead L1 复核不准确时的重试上限
LEAD_PARAM_MAX_RETRY = int(os.environ.get("LEAD_PARAM_MAX_RETRY", "2"))
# Lead 直属 http_request 工具限制（§12.4）：超时与响应大小上限
LEAD_HTTP_TIMEOUT = int(os.environ.get("LEAD_HTTP_TIMEOUT", "30"))
LEAD_HTTP_MAX_SIZE = int(os.environ.get("LEAD_HTTP_MAX_SIZE", str(1024 * 1024)))
# SSRF 防线（foundation.netguard）：仅公网目标（拒绝内网/环回/链路本地/元数据地址）恒生效；
# 可选域名白名单（逗号分隔，非空时仅允许列表内主机）；写方法默认禁用（显式开启才可用）
LEAD_HTTP_ALLOWED_HOSTS = [
    h.strip().lower() for h in os.environ.get("LEAD_HTTP_ALLOWED_HOSTS", "").split(",") if h.strip()
]
LEAD_HTTP_ALLOW_WRITE = os.environ.get("LEAD_HTTP_ALLOW_WRITE", "false").lower() in ("1", "true", "yes")

# === WorkflowTool 工作流工具（docs/WorkflowTool工作流工具方案.md）===
# 总开关：false 时 Lead 不进入 workflow 分支（对话全走常规编排，工具仍注册但不可达）
WORKFLOW_ENABLED = os.environ.get("WORKFLOW_ENABLED", "true").lower() in ("1", "true", "yes")
# journal 根目录（默认 MEDIA_ROOT/workflow_journals；run_id=uuid4 hex 子目录防路径遍历）
WORKFLOW_JOURNAL_ROOT = os.environ.get(
    "WORKFLOW_JOURNAL_ROOT", str(Path(MEDIA_ROOT) / "workflow_journals"),
)
# journal 保留时长（秒）：挂靠现有 cleanup 端点统一清理，默认 7 天
WORKFLOW_JOURNAL_TTL = int(os.environ.get("WORKFLOW_JOURNAL_TTL", "604800"))
# 步骤哈希缓存总开关：resume 时未改步骤直接复用 journal 结果（false = 每次全量重跑）
WORKFLOW_CACHE_ENABLED = os.environ.get("WORKFLOW_CACHE_ENABLED", "true").lower() in ("1", "true", "yes")
# Lead workflow 分支工具循环轮数上限（start/query/resume 交互）
WORKFLOW_MAX_STEPS = int(os.environ.get("WORKFLOW_MAX_STEPS", "2"))
# 流水线内 review 节点轮询算法任务终态的超时（秒）：超时该节点 degraded（审核仍由信号链兜底）
WORKFLOW_TASK_WAIT_TIMEOUT = int(os.environ.get("WORKFLOW_TASK_WAIT_TIMEOUT", "600"))
# review 节点轮询间隔（秒）：2s 起指数退避，至 WORKFLOW_TASK_POLL_INTERVAL_MAX 封顶
WORKFLOW_TASK_POLL_INTERVAL_MIN = int(os.environ.get("WORKFLOW_TASK_POLL_INTERVAL_MIN", "2"))
WORKFLOW_TASK_POLL_INTERVAL_MAX = int(os.environ.get("WORKFLOW_TASK_POLL_INTERVAL_MAX", "10"))
# === decision 节点级 Lead 决策门（问题 3，§12.7）===
# 总开关：false 时所有 decision 节点不再调 Lead，直接继续（等价旧顺序执行）
WORKFLOW_LEAD_GATE_ENABLED = os.environ.get(
    "WORKFLOW_LEAD_GATE_ENABLED", "true").lower() in ("1", "true", "yes")
# workflow 级回退预算：整条流水线允许的总循环次数（防死循环）；超预算 → 强制 abort
WORKFLOW_LEAD_GATE_MAX_LOOPS = int(os.environ.get("WORKFLOW_LEAD_GATE_MAX_LOOPS", "3"))
# decision 门专用编排模型（Lea 读节点结果做继续/回退决策）；缺省回退 LEAD_MODEL→LLM_MODEL
WORKFLOW_LEAD_GATE_MODEL = os.environ.get("WORKFLOW_LEAD_GATE_MODEL", "") or None

# === planner Agent：参数规划 + 算法执行（plan §9，阶段五）===
# 总开关：false 时 planner 不注册进 AGENTS（Lead 无法委派，走旧链路）
PLANNER_ENABLED = os.environ.get("PLANNER_ENABLED", "true").lower() in ("1", "true", "yes")
# 规划决策模型（L0 规则未命中/参数耦合/历史权衡时升级调用）；未设时回退 LLM_MODEL
PLANNER_MODEL = os.environ.get("PLANNER_MODEL", "") or LLM_MODEL
# LLM 升级触发阈值：历史样本数达到该值且规则与历史冲突时才需 LLM 权衡（§9.5 触发③）
PLANNER_MIN_HISTORY = int(os.environ.get("PLANNER_MIN_HISTORY", "5"))
# §3.2 planner 合并优先级（merge_plan_params）："user"=用户/Lead 明确指定优先、planner 只补缺；
# "planner"=规划值覆盖（旧行为，供回归对照）
PLANNER_PRIORITY = os.environ.get("PLANNER_PRIORITY", "user")

# === Review Agent：审核-反思-重跑闭环（plan §10，阶段六）===
# 总开关：false 时 review 不注册进 AGENTS、信号不派发（人工复核/手动重审端点仍可用）
REVIEW_ENABLED = os.environ.get("REVIEW_ENABLED", "true").lower() in ("1", "true", "yes")
# 审核 VLM 模型（L1 三分判断 + 反思合并为一次调用）；未设回退 LLM_VISION_MODEL/LLM_MODEL
REVIEW_MODEL = os.environ.get("REVIEW_MODEL", "")
# L1 VLM 视觉复核开关（false = 仅规则审核，降级规则结论）
REVIEW_VLM_ENABLED = os.environ.get("REVIEW_VLM_ENABLED", "true").lower() in ("1", "true", "yes")
# 任务 SUCCESS 自动入队审核（信号钩子）；false = 仅手动触发（POST /llm/review）
REVIEW_TASK_HOOK = os.environ.get("REVIEW_TASK_HOOK", "true").lower() in ("1", "true", "yes")
# 重跑轮数上限（§10.7）；达到后不再自动重跑，转人工终审
REVIEW_MAX_ROUNDS = int(os.environ.get("REVIEW_MAX_ROUNDS", "3"))
# 静默自动重跑轮数（前 N 轮自动，之后人工确认，§10.7 关键决策③）
REVIEW_AUTO_ROUNDS = int(os.environ.get("REVIEW_AUTO_ROUNDS", "2"))
# 收敛判据窗口：连续 N 轮加权 trigger 评分无改善 → 停转人工（P4）
REVIEW_CONVERGENCE_WINDOW = int(os.environ.get("REVIEW_CONVERGENCE_WINDOW", "2"))
# VLM 审核渲染图边长（P9：审核同属「渲染后发送」，红线#3 修订论证；原始 TIF 不外发）
REVIEW_VLM_MAX_SIDE = int(os.environ.get("REVIEW_VLM_MAX_SIDE", "1024"))
# 审核栅格统计降采样边长（内存有界）
REVIEW_STATS_MAX_SIDE = int(os.environ.get("REVIEW_STATS_MAX_SIDE", "512"))
# 【弃用 v3 §10.7，仅保留定义兼容旧环境变量】REVIEW_MIN_SOFT_BUDGET / REVIEW_MINIMUM_GATE：
# 最低交付标准已改由 Lead LLM 按**整体达成度**语义裁决（大体合理、错误率低，主观 ~85%+ 即达标），
# 不再用「软异常条数预算 + 一票否决」的确定性短路（v2 预算制已弃用）；代码（tasks/review.py、
# agents/lead/review_loop.py、agents/lead/orchestrate.py）已停止读取本组配置。
REVIEW_MIN_SOFT_BUDGET = int(os.environ.get("REVIEW_MIN_SOFT_BUDGET", "2"))
REVIEW_MINIMUM_GATE = os.environ.get("REVIEW_MINIMUM_GATE", "true").lower() in ("1", "true", "yes")

# === Report Agent：AI 报告生成 + 交互式问答（plan §13，阶段八）===
# 总开关：false 时 report 不注册进 AGENTS、信号不派发（手动端点仍可用）
REPORT_ENABLED = os.environ.get("REPORT_ENABLED", "true").lower() in ("1", "true", "yes")
# 报告生成模型（四段式正文 + visual 追问判答）；未设回退 LLM_MODEL
REPORT_MODEL = os.environ.get("REPORT_MODEL", "") or LLM_MODEL
# 任务终态自动入队报告生成（信号钩子）；false = 仅手动触发（POST /llm/report）
REPORT_TASK_HOOK = os.environ.get("REPORT_TASK_HOOK", "true").lower() in ("1", "true", "yes")
# VLM 结果图视觉描述辅助归因（仅渲染图 512px，原始 TIF 不外发，红线#3 论证同 review）
REPORT_VLM_ENABLED = os.environ.get("REPORT_VLM_ENABLED", "true").lower() in ("1", "true", "yes")
# 报告正文生成 token 预算
REPORT_MAX_TOKENS = int(os.environ.get("REPORT_MAX_TOKENS", "2048"))
# report_qa 交互问答回复 token 预算
REPORT_QA_MAX_TOKENS = int(os.environ.get("REPORT_QA_MAX_TOKENS", "2048"))
# 报告同步渲染 Word(.docx) 落盘并写入 result_files（§13 交付扩展）；
# 缺 python-docx/渲染失败一律降级跳过，报告 JSON 不受影响
REPORT_DOCX_ENABLED = os.environ.get("REPORT_DOCX_ENABLED", "true").lower() in ("1", "true", "yes")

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
