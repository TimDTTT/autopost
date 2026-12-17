"""TikTok 发帖（Content Posting API）。两种方式：
- direct：直接发布（Direct Post）。应用没通过审核之前，只能发成“仅自己可见”(SELF_ONLY)
- inbox：送到 TikTok App 的草稿箱（Upload），用户在 App 里点发布，可以公开。视频的文案 TikTok 不会带过去，要在 App 里粘贴
"""
import time
import urllib.parse
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import config, http

API = "https://open.tiktokapis.com/v2"
AUTH_URL = "https://www.tiktok.com/v2/auth/authorize/"
SCOPES = config.TIKTOK_SCOPES

MB = 1024 * 1024
SINGLE_CHUNK_MAX = 64 * MB
CHUNK = 10 * MB


class TikTokError(Exception):
    pass


def redirect_uri() -> str:
    return f"{config.PUBLIC_BASE_URL}/tiktok/callback"


def auth_url(state: str) -> str:
    if not config.TIKTOK_CLIENT_KEY or not config.PUBLIC_BASE_URL:
        raise TikTokError("请先在 .env 里填 TIKTOK_CLIENT_KEY、TIKTOK_CLIENT_SECRET 和 PUBLIC_BASE_URL")
    q = {
        "client_key": config.TIKTOK_CLIENT_KEY,
        "scope": SCOPES,
        "response_type": "code",
        "redirect_uri": redirect_uri(),
        "state": state,
    }
    return AUTH_URL + "?" + urllib.parse.urlencode(q)


def _token_request(form: dict) -> dict:
    form = {"client_key": config.TIKTOK_CLIENT_KEY, "client_secret": config.TIKTOK_CLIENT_SECRET, **form}
    with http.client() as c:
        resp = c.post(f"{API}/oauth/token/", data=form,
                      headers={"Content-Type": "application/x-www-form-urlencoded"})
    data = resp.json()
    if "access_token" not in data:
        raise TikTokError(f"获取 token 失败：{data.get('error_description') or data}")
    return data


def _token_fields(data: dict) -> dict:
    expires = datetime.now(timezone.utc) + timedelta(seconds=int(data.get("expires_in", 86400)))
    return {
        "tt_access_token": data["access_token"],
        "tt_refresh_token": data.get("refresh_token", ""),
        "tt_open_id": data.get("open_id", ""),
        "tt_expires_at": expires.strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


def exchange_code(code: str) -> dict:
    return _token_fields(_token_request({
        "code": code, "grant_type": "authorization_code", "redirect_uri": redirect_uri()}))


def refresh(refresh_token: str) -> dict:
    return _token_fields(_token_request({"grant_type": "refresh_token", "refresh_token": refresh_token}))


def needs_refresh(expires_at: str) -> bool:
    if not expires_at:
        return True
    exp = datetime.strptime(expires_at, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    return exp - datetime.now(timezone.utc) < timedelta(minutes=10)


def _api(token: str, path: str, body: dict | None = None) -> dict:
    with http.client() as c:
        resp = c.post(f"{API}{path}", json=body if body is not None else {},
                      headers={"Authorization": f"Bearer {token}",
                               "Content-Type": "application/json; charset=UTF-8"})
    try:
        data = resp.json()
    except ValueError:
        raise TikTokError(f"HTTP {resp.status_code}: {resp.text[:300]}")
    err = data.get("error") or {}
    if err.get("code") not in (None, "ok"):
        raise TikTokError(f"{err.get('code')}: {err.get('message')}")
    return data.get("data") or {}


def creator_info(token: str) -> dict:
    return _api(token, "/post/publish/creator_info/query/")


def _pick_privacy(options: list[str]) -> str:
    if config.TIKTOK_PRIVACY in options:
        return config.TIKTOK_PRIVACY
    if "SELF_ONLY" in options:
        return "SELF_ONLY"
    if options:
        return options[0]
    raise TikTokError("TikTok 没有返回可用的公开范围")


def _chunks(size: int) -> tuple[int, int]:
    """返回 (chunk_size, total_chunk_count)。余数并入最后一块。"""
    if size <= SINGLE_CHUNK_MAX:
        return size, 1
    return CHUNK, size // CHUNK


def _upload_file(upload_url: str, path: Path, chunk_size: int, total: int):
    size = path.stat().st_size
    with path.open("rb") as f, http.client(timeout=600) as c:
        for i in range(total):
            start = i * chunk_size
            end = size - 1 if i == total - 1 else start + chunk_size - 1
            f.seek(start)
            body = f.read(end - start + 1)
            resp = c.put(upload_url, content=body, headers={
                "Content-Type": "video/mp4",
                "Content-Length": str(len(body)),
                "Content-Range": f"bytes {start}-{end}/{size}",
            })
            if resp.status_code not in (200, 201, 206):
                raise TikTokError(f"上传视频第 {i + 1}/{total} 块失败：HTTP {resp.status_code} {resp.text[:200]}")


def _wait_status(token: str, publish_id: str, tries: int = 12, delay: float = 5.0) -> str:
    """等待发布结果；超时就返回当前状态（TikTok 那边会继续处理）。"""
    status = "PROCESSING"
    for _ in range(tries):
        data = _api(token, "/post/publish/status/fetch/", {"publish_id": publish_id})
        status = data.get("status", status)
        if status == "FAILED":
            raise TikTokError(f"TikTok 处理失败：{data.get('fail_reason')}")
        if status in ("PUBLISH_COMPLETE", "SEND_TO_USER_INBOX"):
            return status
        time.sleep(delay)
    return status


def post(token: str, text: str, images: list[str], video: Path | None, wait: bool = True,
         mode: str = "direct") -> str:
    """images 是公开可访问的 https 图片地址（域名需在 TikTok 后台验证过）。返回 publish_id。
    mode: direct 直接发布；inbox 送到草稿箱。"""
    if not token:
        raise TikTokError("这个客户还没连接 TikTok 账号")
    if not video and not images:
        raise TikTokError("TikTok 只能发视频或图片，不能只发文字")
    if mode == "inbox":
        return _post_inbox(token, text, images, video, wait)

    info = creator_info(token)
    privacy = _pick_privacy(info.get("privacy_level_options") or [])
    common = {
        "privacy_level": privacy,
        "disable_comment": bool(info.get("comment_disabled")),
        "brand_content_toggle": False,
        "brand_organic_toggle": False,
    }

    if video:
        size = video.stat().st_size
        chunk_size, total = _chunks(size)
        data = _api(token, "/post/publish/video/init/", {
            "post_info": {**common, "title": text[:2200],
                          "disable_duet": bool(info.get("duet_disabled")),
                          "disable_stitch": bool(info.get("stitch_disabled"))},
            "source_info": {"source": "FILE_UPLOAD", "video_size": size,
                            "chunk_size": chunk_size, "total_chunk_count": total},
        })
        _upload_file(data["upload_url"], video, chunk_size, total)
    else:
        title = text.split("\n", 1)[0][:90]
        data = _api(token, "/post/publish/content/init/", {
            "post_info": {**common, "title": title, "description": text[:4000], "auto_add_music": True},
            "source_info": {"source": "PULL_FROM_URL", "photo_cover_index": 0, "photo_images": images[:35]},
            "post_mode": "DIRECT_POST",
            "media_type": "PHOTO",
        })

    publish_id = data.get("publish_id", "")
    if wait and publish_id:
        status = _wait_status(token, publish_id)
        return f"{publish_id} ({status}, {privacy})"
    return f"{publish_id} ({privacy})"


def _post_inbox(token: str, text: str, images: list[str], video: Path | None, wait: bool) -> str:
    """送到草稿箱（需要 video.upload 权限）。"""
    if video:
        size = video.stat().st_size
        chunk_size, total = _chunks(size)
        data = _api(token, "/post/publish/inbox/video/init/", {
            "source_info": {"source": "FILE_UPLOAD", "video_size": size,
                            "chunk_size": chunk_size, "total_chunk_count": total}})
        _upload_file(data["upload_url"], video, chunk_size, total)
    else:
        data = _api(token, "/post/publish/content/init/", {
            "post_info": {"title": text.split("\n", 1)[0][:90], "description": text[:4000]},
            "source_info": {"source": "PULL_FROM_URL", "photo_cover_index": 0, "photo_images": images[:35]},
            "post_mode": "MEDIA_UPLOAD",
            "media_type": "PHOTO",
        })
    publish_id = data.get("publish_id", "")
    if wait and publish_id:
        return f"{publish_id} ({_wait_status(token, publish_id)}，草稿箱)"
    return f"{publish_id} (草稿箱)"
