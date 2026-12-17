"""Facebook 主页发帖（Graph API）。需要主页的 Page Access Token。"""
import mimetypes
import time
from pathlib import Path

from . import config, http


class FacebookError(Exception):
    pass


def _base(video: bool = False) -> str:
    host = "graph-video.facebook.com" if video else "graph.facebook.com"
    return f"https://{host}/{config.FB_GRAPH_VERSION}"


def _check(resp) -> dict:
    try:
        data = resp.json()
    except ValueError:
        raise FacebookError(f"HTTP {resp.status_code}: {resp.text[:300]}")
    if resp.status_code >= 400 or "error" in data:
        err = data.get("error", {})
        raise FacebookError(f"{err.get('message') or resp.text[:300]} (code {err.get('code')})")
    return data


def check_page(page_id: str, token: str) -> str:
    """测试连接，返回主页名称。"""
    with http.client() as c:
        data = _check(c.get(f"{_base()}/{page_id}", params={"fields": "name", "access_token": token}))
    return data.get("name", page_id)


def _upload_photo(c, page_id, token, path: Path, caption: str | None, published: bool) -> dict:
    mime = mimetypes.guess_type(path.name)[0] or "image/jpeg"
    data = {"access_token": token, "published": "true" if published else "false"}
    if caption:
        data["message"] = caption
    with path.open("rb") as f:
        return _check(c.post(f"{_base()}/{page_id}/photos", data=data,
                             files={"source": (path.name, f, mime)}))


def post(page_id: str, token: str, text: str, images: list[Path], video: Path | None) -> str:
    """发一条帖子，返回 Facebook 的帖子 ID。"""
    if not page_id or not token:
        raise FacebookError("这个客户还没填写 Facebook 主页 ID 和 Token")
    with http.client(timeout=600) as c:
        if video:
            mime = mimetypes.guess_type(video.name)[0] or "video/mp4"
            with video.open("rb") as f:
                data = _check(c.post(f"{_base(video=True)}/{page_id}/videos",
                                     data={"access_token": token, "description": text},
                                     files={"source": (video.name, f, mime)}))
            return str(data.get("id", ""))

        if len(images) == 1:
            data = _upload_photo(c, page_id, token, images[0], text, published=True)
            return str(data.get("post_id") or data.get("id", ""))

        if images:
            ids = [_upload_photo(c, page_id, token, p, None, published=False)["id"] for p in images]
            form = {"access_token": token, "message": text}
            for i, media_id in enumerate(ids):
                form[f"attached_media[{i}]"] = f'{{"media_fbid":"{media_id}"}}'
            data = _check(c.post(f"{_base()}/{page_id}/feed", data=form))
            return str(data.get("id", ""))

        if not text.strip():
            raise FacebookError("帖子没有文字也没有图片/视频")
        data = _check(c.post(f"{_base()}/{page_id}/feed", data={"access_token": token, "message": text}))
        return str(data.get("id", ""))


# ---------- Reels ----------
def post_reel(page_id: str, token: str, text: str, video: Path, wait: bool = True) -> str:
    """发一条 Reels（竖屏 9:16，3 到 90 秒），返回视频 ID。"""
    if not page_id or not token:
        raise FacebookError("这个客户还没填写 Facebook 主页 ID 和 Token")
    url = f"{_base()}/{page_id}/video_reels"
    with http.client(timeout=600) as c:
        start = _check(c.post(url, data={"access_token": token, "upload_phase": "start"}))
        video_id = str(start["video_id"])
        upload_url = start.get("upload_url") or f"https://rupload.facebook.com/video-upload/{config.FB_GRAPH_VERSION}/{video_id}"
        size = video.stat().st_size
        with video.open("rb") as f:
            _check(c.post(upload_url, content=f.read(),
                          headers={"Authorization": f"OAuth {token}", "offset": "0", "file_size": str(size)}))
        _check(c.post(url, data={"access_token": token, "upload_phase": "finish", "video_id": video_id,
                                 "video_state": "PUBLISHED", "description": text}))
        if wait:
            _wait_reel(c, video_id, token)
    return video_id


def _wait_reel(c, video_id: str, token: str, tries: int = 18, delay: float = 10.0):
    """等 Facebook 处理完；处理出错就报错，超时就算了（多半稍后会发出）。"""
    for _ in range(tries):
        data = _check(c.get(f"{_base()}/{video_id}", params={"fields": "status", "access_token": token}))
        st = data.get("status") or {}
        for phase in ("uploading_phase", "processing_phase", "publishing_phase"):
            p = st.get(phase) or {}
            if p.get("status") == "error":
                err = (p.get("errors") or [{}])[0]
                raise FacebookError(f"Reels {phase} 出错：{err.get('message') or p}")
        if st.get("video_status") == "error":
            raise FacebookError("Reels 处理失败")
        if (st.get("publishing_phase") or {}).get("status") == "complete":
            return
        time.sleep(delay)


# ---------- Messenger ----------
def send_message(token: str, psid: str, text: str) -> str:
    """回复一条 Messenger 消息，返回 message_id。只能在客户最后一条消息后 24 小时内回复。"""
    with http.client(timeout=60) as c:
        data = _check(c.post(f"{_base()}/me/messages", params={"access_token": token}, json={
            "recipient": {"id": psid},
            "messaging_type": "RESPONSE",
            "message": {"text": text[:2000]},
        }))
    return str(data.get("message_id", ""))


def typing_on(token: str, psid: str):
    try:
        with http.client(timeout=15) as c:
            c.post(f"{_base()}/me/messages", params={"access_token": token},
                   json={"recipient": {"id": psid}, "sender_action": "typing_on"})
    except Exception:  # noqa: BLE001 - 打字提示失败不影响回复
        pass


def subscribe_page(page_id: str, token: str, comments: bool = False):
    """让主页把消息事件（和评论 feed）推送到本系统的 webhook。"""
    fields = "messages,messaging_postbacks,message_echoes" + (",feed" if comments else "")
    with http.client() as c:
        _check(c.post(f"{_base()}/{page_id}/subscribed_apps", data={
            "access_token": token, "subscribed_fields": fields}))


# ---------- 评论 ----------
def reply_comment(token: str, comment_id: str, text: str) -> str:
    """在评论下公开回复，返回新评论的 ID。需要 pages_manage_engagement。"""
    with http.client(timeout=60) as c:
        data = _check(c.post(f"{_base()}/{comment_id}/comments",
                             data={"access_token": token, "message": text[:8000]}))
    return str(data.get("id", ""))


def private_reply(token: str, comment_id: str, text: str) -> tuple[str, str]:
    """给评论者发一条私信（每条评论只能发一次，7 天内）。返回 (psid, message_id)。需要 pages_messaging。"""
    with http.client(timeout=60) as c:
        data = _check(c.post(f"{_base()}/me/messages", params={"access_token": token}, json={
            "recipient": {"comment_id": comment_id},
            "message": {"text": text[:2000]},
        }))
    return str(data.get("recipient_id", "")), str(data.get("message_id", ""))
