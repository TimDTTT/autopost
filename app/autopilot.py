"""自动运营：每家店按设定的时间，每天自动剪视频、写文案、排期发布。

每小时跑一次（保存店铺设置时也跑）：看未来 36 小时里每个发布时段，还没安排的就占下这个时段
（auto_slots，同一时段只安排一次——帖子被删了也不会再补），用素材库剪一条视频，剪好直接排期。
内容方向按店铺的“内容方向”轮换（没填就用 DEFAULT_TOPICS）。
"""
import logging
import re
from datetime import datetime, timedelta, timezone

from . import config, db, media, studio

log = logging.getLogger("autopost.autopilot")

DEFAULT_TOPICS = [
    "展示店里最受欢迎的产品或服务",
    "这家店和本地生活的故事",
    "回答客户最常问的一个问题",
    "店里的日常和幕后",
    "为什么选择这家店",
]
MIN_ASSETS = 3
LEAD = timedelta(minutes=15)      # 离发布至少留 15 分钟剪辑
HORIZON = timedelta(hours=36)


def parse_times(text: str) -> list[tuple[int, int]]:
    """'11:45, 19:30' -> [(11, 45), (19, 30)]；格式不对抛 ValueError。"""
    out = []
    for part in re.split(r"[,，;；\s]+", (text or "").strip()):
        if not part:
            continue
        m = re.fullmatch(r"(\d{1,2})[:：](\d{2})", part)
        if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
            raise ValueError(f"时间格式不对：{part}（例：11:45, 19:30）")
        out.append((int(m.group(1)), int(m.group(2))))
    if len(out) > 6:
        raise ValueError("每天最多 6 条")
    return sorted(set(out))


def topics(client: dict) -> list[str]:
    lines = [t.strip() for t in (client.get("auto_topics") or "").splitlines() if t.strip()]
    return lines or DEFAULT_TOPICS


def upcoming_slots(client: dict, now: datetime | None = None) -> list[str]:
    """未来 36 小时内的发布时段（UTC 字符串），按时间排序。"""
    now = now or datetime.now(timezone.utc)
    local_now = now.astimezone(config.TIMEZONE)
    out = []
    for day in range(3):
        date = (local_now + timedelta(days=day)).date()
        for h, m in parse_times(client.get("auto_times") or ""):
            local = datetime(date.year, date.month, date.day, h, m, tzinfo=config.TIMEZONE)
            utc = local.astimezone(timezone.utc)
            if now + LEAD <= utc <= now + HORIZON:
                out.append(utc.strftime("%Y-%m-%dT%H:%M:%SZ"))
    return sorted(out)


def platforms_for(client: dict) -> list[str]:
    out = []
    if client.get("fb_page_id") and client.get("fb_page_token") and client.get("fb_status") != "error":
        out.append("facebook_reel")
    if client.get("tt_access_token") and client.get("tt_status") != "error":
        out.append("tiktok")
    return out


def plan(client: dict, now: datetime | None = None) -> int:
    """给一家店补齐未来的帖子，返回这次新安排了几条。原因记在 auto_note。"""
    if not int(client.get("autopilot") or 0):
        return 0
    note, created = "", 0
    platforms = platforms_for(client)
    try:
        slots = upcoming_slots(client, now)
    except ValueError as e:
        slots, note = [], str(e)
    if not note and not media.available():
        note = "服务器没装 ffmpeg"
    elif not note and not platforms:
        note = "没有正常连接的账号"
    elif not note and db.count_assets(client["id"]) < MIN_ASSETS:
        note = f"素材不够（至少 {MIN_ASSETS} 个）"
    if not note:
        pool = topics(client)
        for slot in slots:
            if not db.claim_slot(client["id"], slot):
                continue
            topic = pool[(db.count_slots(client["id"]) - 1) % len(pool)]
            try:
                post_id = studio.create_video(client["id"], None, topic, schedule_at=slot,
                                              source="auto", platforms=platforms)
            except ValueError as e:
                note = str(e)
                break
            db.set_slot_post(client["id"], slot, post_id)
            created += 1
            log.info("自动运营：%s 安排 %s（%s）", client["name"], slot, topic)
    if note != (client.get("auto_note") or ""):
        db.save_client({"auto_note": note}, client["id"])
    return created


def run():
    """定时任务：所有开了自动运营的店铺。"""
    for c in db.list_clients():
        if int(c.get("autopilot") or 0):
            try:
                plan(c)
            except Exception:  # noqa: BLE001
                log.exception("自动运营失败 client %s", c["id"])
