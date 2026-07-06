# 项目常量定义
import os

from dotenv import load_dotenv


# 项目根目录
PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))

# 自动加载项目根目录下的 .env 文件（GLM_API_KEY 等配置）
load_dotenv(os.path.join(PROJECT_ROOT, ".env"))

# 保存剪映草稿的目录
DRAFT_DIR = os.path.join(PROJECT_ROOT, "output", "draft")

# 日志目录
LOG_DIR = os.path.join(PROJECT_ROOT, "logs")

# 临时文件目录
TEMP_DIR = os.path.join(PROJECT_ROOT, "temp")

# 视频生成任务完成结果（SQLite 持久化）
VIDEO_GEN_TASK_DB_PATH = os.path.join(PROJECT_ROOT, "db", "video_gen_tasks.sqlite3")

# 视频生成任务：生成视频在 COS 上的可访问保留天数（预签名下载 URL 有效期，环境变量覆盖）
VIDEO_GEN_RETENTION_DAYS = max(1, int(os.getenv("VIDEO_GEN_RETENTION_DAYS", "7")))

# 剪映草稿的下载路径
DRAFT_URL = os.getenv("DRAFT_URL", "http://127.0.0.1:30000/openapi/capcut-mate/v1/get_draft")

# 将本地 output 文件路径转成一个下载 URL
DOWNLOAD_URL = os.getenv("DOWNLOAD_URL", "http://127.0.0.1:30000/")

# 草稿提示URL
TIP_URL = os.getenv("TIP_URL", "https://docs.jcaigc.cn/")

# 贴纸配置文件路径
STICKER_CONFIG_PATH = os.path.join(os.path.dirname(__file__), "config", "sticker.json")

# 花字配置文件路径
HUAZI_CONFIG_PATH = os.path.join(os.path.dirname(__file__), "config", "huazi.json")

# 模板目录路径
TEMPLATE_DIR = os.path.join(os.path.dirname(__file__), "template")

# 剪映草稿保存路径（下载剪映草稿保存位置）-- 云渲染必需配置
# DRAFT_SAVE_PATH = "C:/Users/Administrator/AppData/Local/JianyingPro/User Data/Projects/com.lveditor.draft"
DRAFT_SAVE_PATH = os.getenv(
    "DRAFT_SAVE_PATH",
    "C:/Users/86151/AppData/Local/JianyingPro/User Data/Projects/com.lveditor.draft",
)

# 腾讯云对象存储配置（优先）
COS_SECRET_ID = os.getenv("COS_SECRET_ID", "")
COS_SECRET_KEY = os.getenv("COS_SECRET_KEY", "")
COS_BUCKET_NAME = os.getenv("COS_BUCKET_NAME", "")
COS_REGION = os.getenv("COS_REGION", "")

# 阿里云对象存储配置（COS 未配置时作为兜底）
OSS_ACCESS_KEY_ID = os.getenv("OSS_ACCESS_KEY_ID", "")
OSS_ACCESS_KEY_SECRET = os.getenv("OSS_ACCESS_KEY_SECRET", "")
OSS_BUCKET_NAME = os.getenv("OSS_BUCKET_NAME", "")
OSS_ENDPOINT = os.getenv("OSS_ENDPOINT", "")

# 对象存储上传目录前缀（根目录），COS / OSS 共用。
# 最终 object key 格式：[前缀/]yyyy-MM-dd/文件名；前缀为空时文件落在桶根目录下的日期目录中。
# 首尾多余的 / 会自动去除。
#
# 配置示例（环境变量 STORAGE_UPLOAD_PREFIX）：
#   未设置或留空     -> 2026-06-15/video.mp4
#   capcut-mate       -> capcut-mate/2026-06-15/video.mp4
#   prod/capcut-mate  -> prod/capcut-mate/2026-06-15/video.mp4
#   /capcut-mate/     -> capcut-mate/2026-06-15/video.mp4（与上相同）
STORAGE_UPLOAD_PREFIX = os.getenv("STORAGE_UPLOAD_PREFIX", "")

# APIKEY启用配置-默认启用 -- 云渲染必需配置（环境变量 true / false，大小写不敏感）
ENABLE_APIKEY = os.getenv("ENABLE_APIKEY", "true").strip().lower() == "true"

# 文件下载大小限制（字节），默认200MB
DOWNLOAD_FILE_SIZE_LIMIT = int(os.getenv("DOWNLOAD_FILE_SIZE_LIMIT", str(200 * 1024 * 1024)))

# ──────────────────────────────────────────────────────────────
# GLM（智谱 AI）配置 —— 统一在后端管理，前端无需传参
# 通过环境变量或 .env 覆盖默认值
# ──────────────────────────────────────────────────────────────
GLM_API_BASE = os.getenv("GLM_API_BASE", "https://open.bigmodel.cn/api/paas/v4")
GLM_MODEL = os.getenv("GLM_MODEL", "glm-4.5")
GLM_VISION_MODEL = os.getenv("GLM_VISION_MODEL", "glm-4v-flash")
GLM_API_KEY = os.getenv("GLM_API_KEY", "")
GLM_MAX_VISUAL_FRAMES = int(os.getenv("GLM_MAX_VISUAL_FRAMES", "4"))
GLM_TEMPERATURE = float(os.getenv("GLM_TEMPERATURE", "0.2"))

# Wusound 悟声 TTS configuration. Override paths from .env if the official
# endpoint differs from the defaults below.
WUSOUND_API_BASE = os.getenv("WUSOUND_API_BASE", "https://v1.wusound.cn")
WUSOUND_API_KEY = os.getenv("WUSOUND_API_KEY", "")
WUSOUND_AUTH_HEADER = os.getenv("WUSOUND_AUTH_HEADER", "Authorization")
WUSOUND_AUTH_PREFIX = os.getenv("WUSOUND_AUTH_PREFIX", "Bearer")
WUSOUND_VOICES_PATH = os.getenv("WUSOUND_VOICES_PATH", "/api/voice")
WUSOUND_GENERATE_PATH = os.getenv(
    "WUSOUND_GENERATE_PATH",
    os.getenv("WUSOUND_ASYNC_GENERATE_PATH", "/api/tts/generate"),
)
WUSOUND_POLL_INTERVAL_SECONDS = float(os.getenv("WUSOUND_POLL_INTERVAL_SECONDS", "3"))
WUSOUND_TIMEOUT = int(os.getenv("WUSOUND_TIMEOUT", "500"))
