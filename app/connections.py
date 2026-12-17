"""检查每家店的 Facebook 主页和 TikTok 账号是否正常连接，结果存在店铺上，页面显示状态。

什么时候检查：保存店铺设置、点“检查连接”、连接 TikTok 之后、每 6 小时一次；
发布时遇到 token 失效的错误也会立即标记。
状态：fb_status / tt_status = ""（未连接）、ok、limited（TikTok 仅自己可见）、error
"""
import logging
import re

from . import db, facebook, publisher, tiktok

log = logging.getLogger("autopost.connections")

LABEL = {"": "未连接", "ok": "已连接", "limited": "仅自己可见", "error": "连接失败"}
CSS = {"": "", "ok": "s-live", "limited": "s-partial", "error": "s-failed"}

# 这些错误说明 token 失效或权限不够，要重新连接
_FB_AUTH = re.compile(r"code (190|102|10|200)\)|access token|OAuthException", re.I)
_TT_AUTH = re.compile(r"access_token|scope_not_authorized|token", re.I)


def check_facebook(client: dict) -> str:
    if not (client.get("fb_page_id") and client.get("fb_page_token")):
        db.save_client({"fb_status": "", "fb_error": "", "fb_page_name": "", "fb_checked_at": db.now_utc()}, client["id"])
        return ""
    try:
        name = facebook.check_page(client["fb_page_id"], client["fb_page_token"])
        fields = {"fb_status": "ok", "fb_error": "", "fb_page_name": name}
    except Exception as e:  # noqa: BLE001
        fields = {"fb_status": "error", "fb_error": str(e)[:300]}
    fields["fb_checked_at"] = db.now_utc()
    db.save_client(fields, client["id"])
    return fields["fb_status"]


def check_tiktok(client: dict) -> str:
    if not client.get("tt_access_token"):
        db.save_client({"tt_status": "", "tt_error": "", "tt_checked_at": db.now_utc()}, client["id"])
        return ""
    try:
        info = tiktok.creator_info(publisher._tiktok_token(client))  # 快过期会先续期
        options = info.get("privacy_level_options") or []
        status = "limited" if options and set(options) <= {"SELF_ONLY"} else "ok"
        fields = {"tt_status": status, "tt_error": ""}
        if info.get("creator_username"):
            fields["tt_username"] = info["creator_username"]
    except Exception as e:  # noqa: BLE001
        fields = {"tt_status": "error", "tt_error": str(e)[:300]}
    fields["tt_checked_at"] = db.now_utc()
    db.save_client(fields, client["id"])
    return fields["tt_status"]


def check(client_id: int):
    client = db.get_client(client_id)
    if client:
        check_facebook(client)
        check_tiktok(db.get_client(client_id))


def check_all():
    """定时任务：检查所有店铺。"""
    for c in db.list_clients():
        try:
            check(c["id"])
        except Exception:  # noqa: BLE001
            log.exception("检查连接失败 client %s", c["id"])


def note_publish(client_id: int, platform: str, ok: bool, error: str = ""):
    """发布结果顺便更新连接状态：成功 = 连接正常；token 类错误 = 连接失败。"""
    if platform.startswith("facebook"):
        if ok:
            db.save_client({"fb_status": "ok", "fb_error": ""}, client_id)
        elif _FB_AUTH.search(error):
            db.save_client({"fb_status": "error", "fb_error": error[:300]}, client_id)
    elif platform == "tiktok":
        client = db.get_client(client_id) or {}
        if ok and client.get("tt_status") != "limited":
            db.save_client({"tt_status": "ok", "tt_error": ""}, client_id)
        elif not ok and _TT_AUTH.search(error):
            db.save_client({"tt_status": "error", "tt_error": error[:300]}, client_id)
