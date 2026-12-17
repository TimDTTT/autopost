"""素材库 + 自动剪辑：上传素材、选素材、AI 写字、剪成竖屏视频、存成草稿。

剪辑在后台线程里跑：先建一条状态为 rendering 的帖子，剪好变成 draft（视频在 media 里），失败变成 failed，
原因记在 results 表（platform = "render"）。
"""
import logging
import random
import threading
import uuid
from pathlib import Path

from . import ai, config, db, media

log = logging.getLogger("autopost.studio")

MUSIC_EXT = {".mp3", ".m4a", ".aac", ".wav", ".ogg"}
VIDEO_PLATFORMS = ["facebook_reel", "tiktok"]
PICK = 8  # 自动挑素材时最多挑几个（够剪 15 秒左右）


def music_dir() -> Path:
    d = config.DATA_DIR / "music"
    d.mkdir(parents=True, exist_ok=True)
    return d


def list_music() -> list[str]:
    return sorted(p.name for p in music_dir().iterdir() if p.suffix.lower() in MUSIC_EXT)


def thumb_name(file: str) -> str:
    return f"thumbs/{Path(file).stem}.jpg"


def add_asset(client_id: int, file: str) -> int:
    """登记一个已存进 MEDIA_DIR 的文件：读尺寸时长、做缩略图。坏文件删掉并报错。"""
    path = config.MEDIA_DIR / file
    try:
        info = media.probe(path)
        media.thumbnail(path, config.MEDIA_DIR / thumb_name(file), info["kind"])
    except media.MediaError as e:
        path.unlink(missing_ok=True)
        raise ValueError(f"{file}：{e}")
    return db.add_asset(client_id, file, info["kind"], info["width"], info["height"], info["duration"])


def delete_asset(asset_id: int):
    file = db.delete_asset(asset_id)
    if file:
        (config.MEDIA_DIR / file).unlink(missing_ok=True)
        (config.MEDIA_DIR / thumb_name(file)).unlink(missing_ok=True)


def start(post_id: int, job):
    """后台跑剪辑；测试里替换成同步执行。"""
    threading.Thread(target=job, daemon=True, name=f"render-{post_id}").start()


def create_video(client_id: int, asset_ids: list[int] | None = None, topic: str = "",
                 schedule_at: str | None = None, source: str = "", platforms: list[str] | None = None) -> int:
    """建一条“剪辑中”的帖子并在后台剪辑，返回帖子 ID。asset_ids 为空就自动挑。
    schedule_at（UTC）：剪好后直接排期到这个时间；否则存成草稿。"""
    if not media.available():
        raise ValueError("服务器没装 ffmpeg")
    assets = db.get_assets(asset_ids) if asset_ids else db.pick_assets(client_id, PICK)
    assets = [a for a in assets if a["client_id"] == client_id]
    if not assets:
        raise ValueError("素材库是空的，先上传照片或视频")
    post_id = db.create_post(client_id, "", [], platforms or VIDEO_PLATFORMS, schedule_at, "rendering",
                             source=source, topic=topic)
    start(post_id, lambda: render(post_id, client_id, assets, topic, schedule_at))
    return post_id


def render(post_id: int, client_id: int, assets: list[dict], topic: str = "", schedule_at: str | None = None):
    client = db.get_client(client_id)
    hook, caption = "", ""
    if ai.enabled():
        try:
            hook, caption = ai.video_copy(client, topic)
        except ai.AIError as e:
            log.warning("AI 写视频文案失败：%s", e)
    items = [{"path": config.MEDIA_DIR / a["file"], "kind": a["kind"], "width": a["width"],
              "height": a["height"], "duration": a["duration"]} for a in assets]
    tracks = list_music()
    music = music_dir() / random.choice(tracks) if tracks else None
    name = f"{uuid.uuid4().hex}.mp4"
    try:
        media.make_reel(items, config.MEDIA_DIR / name, hook=hook, music=music, size=media.SIZE)
    except Exception as e:  # noqa: BLE001
        log.warning("剪辑失败 post %s：%s", post_id, e)
        (config.MEDIA_DIR / name).unlink(missing_ok=True)
        if db.get_post(post_id):
            db.add_result(post_id, "render", False, error=str(e)[:1000])
            db.update_post(post_id, status="failed")
        return
    if not db.get_post(post_id):  # 剪辑时帖子被删了
        (config.MEDIA_DIR / name).unlink(missing_ok=True)
        return
    db.mark_assets_used([a["id"] for a in assets])
    if schedule_at:
        db.update_post(post_id, text=caption, media=[name], status="scheduled", scheduled_at=schedule_at)
    else:
        db.update_post(post_id, text=caption, media=[name], status="draft")
