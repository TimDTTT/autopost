"""把到点的帖子发到各个平台。"""
import logging
import threading

from . import config, db, facebook, tiktok

log = logging.getLogger("autopost")

VIDEO_EXT = {".mp4", ".mov", ".m4v", ".webm"}
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".gif"}
PLATFORMS = {"facebook": "Facebook", "facebook_reel": "FB Reels", "tiktok": "TikTok"}

_lock = threading.Lock()


def split_media(names: list[str]):
    paths = [config.MEDIA_DIR / n for n in names]
    videos = [p for p in paths if p.suffix.lower() in VIDEO_EXT]
    images = [p for p in paths if p.suffix.lower() in IMAGE_EXT]
    return images, (videos[0] if videos else None)


def _tiktok_token(client: dict) -> str:
    if client.get("tt_refresh_token") and tiktok.needs_refresh(client.get("tt_expires_at", "")):
        fields = tiktok.refresh(client["tt_refresh_token"])
        db.save_client(fields, client["id"])
        client.update(fields)
    return client.get("tt_access_token", "")


def tiktok_mode(client: dict) -> str:
    """店铺设置 tt_mode：auto（默认：仅自己可见时送草稿箱，否则直接发）/ direct / inbox。"""
    mode = client.get("tt_mode") or "auto"
    if mode == "auto":
        return "inbox" if client.get("tt_status") == "limited" else "direct"
    return mode


def _publish_one(platform: str, client: dict, post: dict) -> str:
    images, video = split_media(post["media"])
    if platform == "facebook":
        return facebook.post(client["fb_page_id"], client["fb_page_token"], post["text"], images, video)
    if platform == "facebook_reel":
        if not video or images:
            raise facebook.FacebookError("Reels 只能发一个视频")
        return facebook.post_reel(client["fb_page_id"], client["fb_page_token"], post["text"], video)
    if platform == "tiktok":
        urls = []
        if images and not video:
            if not config.PUBLIC_BASE_URL:
                raise tiktok.TikTokError("TikTok 图片帖需要设置 PUBLIC_BASE_URL（并在 TikTok 后台验证域名）")
            urls = [f"{config.PUBLIC_BASE_URL}/media/{p.name}" for p in images]
        return tiktok.post(_tiktok_token(client), post["text"], urls, video, mode=tiktok_mode(client))
    raise ValueError(f"未知平台 {platform}")


def _note(client_id: int, platform: str, ok: bool, error: str = ""):
    from . import connections  # connections 也用到本模块，延迟导入避免循环
    try:
        connections.note_publish(client_id, platform, ok, error)
    except Exception:  # noqa: BLE001 - 状态记录失败不影响发布
        log.exception("更新连接状态失败")


def publish_post(post_id: int) -> str:
    """发布一条已被 claim 的帖子。已成功的平台不会重复发。返回最终状态。"""
    post = db.get_post(post_id)
    client = db.get_client(post["client_id"]) if post else None
    if not post or not client:
        return "failed"
    done = db.succeeded_platforms(post_id)
    for platform in post["platforms"]:
        if platform in done:
            continue
        try:
            remote = _publish_one(platform, client, post)
            db.add_result(post_id, platform, True, remote_id=remote)
            _note(client["id"], platform, True)
            done.add(platform)
            log.info("post %s -> %s ok %s", post_id, platform, remote)
        except Exception as e:  # noqa: BLE001 - 记录任何错误，继续发其他平台
            db.add_result(post_id, platform, False, error=str(e)[:1000])
            _note(client["id"], platform, False, str(e))
            log.warning("post %s -> %s failed: %s", post_id, platform, e)

    wanted = set(post["platforms"])
    if wanted and wanted <= done:
        status = "done"
    elif done & wanted:
        status = "partial"
    else:
        status = "failed"
    db.update_post(post_id, status=status)
    return status


def run_due():
    """定时任务：发布所有到点的帖子。"""
    if not _lock.acquire(blocking=False):
        return
    try:
        for post_id in db.due_post_ids():
            if db.claim_post(post_id):
                publish_post(post_id)
    finally:
        _lock.release()
