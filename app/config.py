"""所有配置都从环境变量（.env）读取。"""
import os
from pathlib import Path
from zoneinfo import ZoneInfo


def _env(key: str, default: str = "") -> str:
    return os.environ.get(key, default).strip()


DATA_DIR = Path(_env("DATA_DIR", "./data")).resolve()
MEDIA_DIR = DATA_DIR / "media"
DB_PATH = DATA_DIR / "autopost.db"

# 后台登录账号（HTTP Basic）
ADMIN_USER = _env("ADMIN_USER", "admin")
ADMIN_PASSWORD = _env("ADMIN_PASSWORD")

# 表单里填写的时间按这个时区理解
TIMEZONE = ZoneInfo(_env("TIMEZONE", "Asia/Vientiane"))

# 系统对外的 https 地址，例如 https://post.548980.online（TikTok 回调和图片帖要用）
PUBLIC_BASE_URL = _env("PUBLIC_BASE_URL").rstrip("/")

# Facebook
FB_GRAPH_VERSION = _env("FB_GRAPH_VERSION", "v26.0")
# Messenger 自动回复（Meta 应用后台里的 App ID / App Secret，以及你自己定的验证口令）
FB_APP_ID = _env("FB_APP_ID")
FB_APP_SECRET = _env("FB_APP_SECRET")
FB_VERIFY_TOKEN = _env("FB_VERIFY_TOKEN")
# 店主/员工亲自回复后，AI 暂停这个对话多少小时
HUMAN_PAUSE_HOURS = float(_env("HUMAN_PAUSE_HOURS", "12") or 12)
# AI 回复时参考最近多少条消息
AI_HISTORY = int(_env("AI_HISTORY", "12") or 12)

# TikTok
TIKTOK_CLIENT_KEY = _env("TIKTOK_CLIENT_KEY")
TIKTOK_CLIENT_SECRET = _env("TIKTOK_CLIENT_SECRET")
# 想用的公开范围；如果账号不允许（例如应用未过审核），会自动退回 SELF_ONLY
TIKTOK_PRIVACY = _env("TIKTOK_PRIVACY", "PUBLIC_TO_EVERYONE")
# 授权时要的权限。video.upload 用于“送到草稿箱”，需要在 TikTok 开发者后台的 Content Posting API 里打开
TIKTOK_SCOPES = _env("TIKTOK_SCOPES", "user.info.basic,video.publish,video.upload")

# AI 文案（任何 OpenAI 兼容接口）
AI_BASE_URL = _env("AI_BASE_URL").rstrip("/")
AI_API_KEY = _env("AI_API_KEY")
AI_MODEL = _env("AI_MODEL")

# 定时检查间隔（秒）
POLL_SECONDS = int(_env("POLL_SECONDS", "60") or 60)

MAX_UPLOAD_MB = int(_env("MAX_UPLOAD_MB", "500") or 500)
