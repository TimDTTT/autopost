"""内容工坊：店家给一组素材（照片、截图、视频）和一句说明 → AI 看素材 → 写 Facebook 和 TikTok 两套内容。

只生成内容，不发布；店家可以改、复制、存成帖子草稿。生成在后台线程里跑（看图要几十秒），
pack 状态 working → done / failed。重写时带上店家的意见，勾“记住”就把意见存进店铺的 style_notes。
"""
import logging
import threading

from . import ai, config, db, media

log = logging.getLogger("autopost.workshop")

MAX_IMAGES = 8    # 一次最多给 AI 看几张（图片 + 视频截帧）
VIDEO_FRAMES = 3


def start(pack_id: int, job):
    """后台生成；测试里替换成同步执行。"""
    threading.Thread(target=job, daemon=True, name=f"pack-{pack_id}").start()


def create(client_id: int, asset_ids: list[int], note: str) -> int:
    if not ai.enabled():
        raise ValueError("还没配置 AI：请在 .env 里填 AI_BASE_URL、AI_API_KEY、AI_MODEL")
    assets = [a for a in db.get_assets(asset_ids) if a["client_id"] == client_id]
    if not assets and not note.strip():
        raise ValueError("给点素材或写一句说明")
    pack_id = db.create_pack(client_id, [a["id"] for a in assets], note.strip())
    start(pack_id, lambda: run(pack_id))
    return pack_id


def redo(pack_id: int, feedback: str = "", remember: bool = False) -> bool:
    pack = db.get_pack(pack_id)
    if not pack:
        return False
    feedback = feedback.strip()
    if feedback and remember:
        client = db.get_client(pack["client_id"])
        notes = (client.get("style_notes") or "").strip()
        if feedback not in notes.splitlines():
            db.save_client({"style_notes": (notes + "\n" + feedback).strip()}, client["id"])
    if not db.start_pack(pack_id):
        return False
    db.update_pack(pack_id, feedback=feedback)
    start(pack_id, lambda: run(pack_id, feedback, pack["result"]))
    return True


def images_for(assets: list[dict]) -> tuple[list[bytes], list[str]]:
    """给 AI 看的图片，和看不了的原因。图片优先，视频各截几帧，总数封顶。"""
    images, problems = [], []
    for a in sorted(assets, key=lambda a: a["kind"] != "image"):
        room = MAX_IMAGES - len(images)
        if room <= 0:
            break
        path = config.MEDIA_DIR / a["file"]
        try:
            if a["kind"] == "image":
                images.append(media.ai_image(path))
            elif media.available():
                images += media.ai_frames(path, a["duration"], min(VIDEO_FRAMES, room))
            else:
                problems.append("服务器没装 ffmpeg，看不了视频")
        except media.MediaError as e:
            problems.append(str(e))
    return images, problems


def describe(assets: list[dict]) -> str:
    photos = sum(a["kind"] == "image" for a in assets)
    videos = [a for a in assets if a["kind"] == "video"]
    parts = [f"{photos} 张照片/截图"] if photos else []
    if videos:
        parts.append(f"{len(videos)} 段视频（" + "、".join(f"{a['duration']:.0f} 秒" for a in videos) + "）")
    return "，".join(parts)


def run(pack_id: int, feedback: str = "", previous: dict | None = None):
    pack = db.get_pack(pack_id)
    if not pack:
        return
    client = db.get_client(pack["client_id"])
    assets = db.get_assets(pack["asset_ids"])
    try:
        images, problems = images_for(assets)
        result, saw = ai.content_pack(client, pack["note"], images, describe(assets), feedback, previous)
    except Exception as e:  # noqa: BLE001
        log.warning("内容工坊 %s 失败：%s", pack_id, e)
        if db.get_pack(pack_id):
            db.update_pack(pack_id, status="failed", error=str(e)[:1000])
        return
    if problems:
        result["problems"] = problems
    if db.get_pack(pack_id):
        db.update_pack(pack_id, status="done", result=result, vision=1 if saw else 0)


def post_media(assets: list[dict], platform: str) -> list[str]:
    """存成帖子草稿时带上的素材：有照片就放照片（最多 10 张），否则放第一个视频。
    TikTok 优先视频。"""
    photos = [a["file"] for a in assets if a["kind"] == "image"][:10]
    videos = [a["file"] for a in assets if a["kind"] == "video"][:1]
    if platform == "tiktok":
        return videos or photos
    return photos or videos


def tiktok_text(tt: dict) -> str:
    return "\n\n".join(x for x in (tt.get("caption", ""), tt.get("hashtags", "")) if x)
