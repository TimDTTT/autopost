"""Facebook Messenger 自动回复。

流程：Meta 把消息推送到 /webhooks/facebook → 存进对话 → AI 生成回复 → 通过 Send API 回给客户。
- 店主/员工在 Facebook 里亲自回复后，这个对话的 AI 暂停 HUMAN_PAUSE_HOURS 小时
- AI 判断需要真人处理（下单、投诉、资料里没有的问题）时，发一句过渡话，然后标记“待人工”并暂停 AI
"""
import hashlib
import hmac
import logging
import threading
from datetime import datetime, timedelta, timezone

from . import ai, comments, config, db, facebook

log = logging.getLogger("autopost.messenger")

_locks: dict[int, threading.Lock] = {}
_locks_guard = threading.Lock()


def _conv_lock(conv_id: int) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault(conv_id, threading.Lock())


def verify_signature(body: bytes, header: str) -> bool:
    if not config.FB_APP_SECRET or not header or not header.startswith("sha256="):
        return False
    expected = hmac.new(config.FB_APP_SECRET.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header[7:])


def _ts(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse(ts: str | None) -> datetime | None:
    if not ts:
        return None
    return datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def is_paused(conv: dict) -> bool:
    until = _parse(conv.get("paused_until"))
    return bool(until and until > datetime.now(timezone.utc))


def pause(conv_id: int, hours: float | None = None, needs_human: bool | None = None):
    until = datetime.now(timezone.utc) + timedelta(hours=hours if hours is not None else config.HUMAN_PAUSE_HOURS)
    fields = {"paused_until": _ts(until)}
    if needs_human is not None:
        fields["needs_human"] = 1 if needs_human else 0
    db.update_conversation(conv_id, **fields)


def resume(conv_id: int):
    db.update_conversation(conv_id, paused_until="", needs_human=0)


def _event_text(event: dict) -> str:
    msg = event.get("message") or {}
    if msg.get("text"):
        return msg["text"]
    if msg.get("attachments"):
        kinds = {a.get("type", "file") for a in msg["attachments"]}
        label = {"image": "图片", "video": "视频", "audio": "语音", "file": "文件", "location": "位置"}
        return "[客户发来" + "、".join(label.get(k, k) for k in kinds) + "]"
    if event.get("postback"):
        return event["postback"].get("title") or event["postback"].get("payload") or ""
    return ""


def handle_payload(payload: dict):
    """处理一次 webhook 推送（可能包含多条消息事件和评论事件）。"""
    if payload.get("object") != "page":
        return
    for entry in payload.get("entry", []):
        page_id = str(entry.get("id", ""))
        for event in entry.get("messaging", []):
            try:
                handle_event(page_id, event)
            except Exception:  # noqa: BLE001
                log.exception("处理 Messenger 事件失败")
        for change in entry.get("changes", []):
            if change.get("field") != "feed":
                continue
            try:
                comments.handle_change(page_id, change.get("value") or {})
            except Exception:  # noqa: BLE001
                log.exception("处理评论事件失败")


def handle_event(page_id: str, event: dict):
    client = db.client_by_page(page_id)
    if not client:
        return
    msg = event.get("message") or {}

    # 主页自己发出去的消息（回声）
    if msg.get("is_echo"):
        mid = msg.get("mid", "")
        if mid and db.message_exists(mid):
            return  # 本系统发出的
        if config.FB_APP_ID and str(msg.get("app_id", "")) == config.FB_APP_ID:
            return  # 本系统发出的（回声比保存先到）
        psid = str((event.get("recipient") or {}).get("id", ""))
        if not psid:
            return
        conv = db.get_or_create_conversation(client["id"], psid)
        if db.add_message(conv["id"], "human", msg.get("text") or "[员工发送了附件]", mid):
            pause(conv["id"])  # 真人接手了，AI 先让开
        return

    psid = str((event.get("sender") or {}).get("id", ""))
    text = _event_text(event)
    if not psid or not text or psid == page_id:
        return
    conv = db.get_or_create_conversation(client["id"], psid)
    mid = msg.get("mid") or (event.get("postback") or {}).get("mid")
    if not db.add_message(conv["id"], "customer", text, mid):
        return  # Meta 重发的重复消息

    if not int(client.get("auto_reply") or 0):
        return
    with _conv_lock(conv["id"]):
        conv = db.get_conversation(conv["id"])
        if is_paused(conv):
            return
        _auto_reply(client, conv)


def _auto_reply(client: dict, conv: dict):
    token = client.get("fb_page_token", "")
    if not token:
        return
    psid = conv["psid"]

    if ai.enabled():
        facebook.typing_on(token, psid)
        history = db.messages_for(conv["id"], limit=config.AI_HISTORY)
        try:
            text, handoff = ai.reply(client, history)
        except ai.AIError as e:
            log.warning("AI 回复失败：%s", e)
            text, handoff = None, True
        if text:
            _send(token, conv["id"], psid, text, "ai")
        if handoff:
            pause(conv["id"], needs_human=True)
            if not text:
                _send_away(client, conv)
        return

    _send_away(client, conv)


def _send_away(client: dict, conv: dict):
    """没有 AI 或 AI 出错时，用固定的自动回复；同一个对话 12 小时内只发一次。"""
    away = (client.get("away_message") or "").strip()
    if not away:
        return
    last = _parse(db.last_message_time(conv["id"], "auto"))
    if last and datetime.now(timezone.utc) - last < timedelta(hours=12):
        return
    _send(client["fb_page_token"], conv["id"], conv["psid"], away, "auto")


def _send(token: str, conv_id: int, psid: str, text: str, sender: str):
    try:
        mid = facebook.send_message(token, psid, text)
    except facebook.FacebookError as e:
        log.warning("发送 Messenger 消息失败：%s", e)
        db.add_message(conv_id, "error", f"发送失败：{e}")
        return
    db.add_message(conv_id, sender, text, mid or None)


def manual_reply(conv_id: int, text: str):
    """在本系统后台手动回复，并暂停 AI。"""
    conv = db.get_conversation(conv_id)
    client = db.get_client(conv["client_id"])
    mid = facebook.send_message(client["fb_page_token"], conv["psid"], text)
    db.add_message(conv_id, "human", text, mid or None)
    db.update_conversation(conv_id, unread=0)
    pause(conv_id, needs_human=False)
