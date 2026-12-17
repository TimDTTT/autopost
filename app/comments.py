"""Facebook 评论自动回复：公开回复 + 私信。

流程：Meta 把主页 feed 的评论推送到 /webhooks/facebook → 存进 comments 表（按 comment_id 去重）
→ AI（或店铺填的固定话术）决定公开回复什么、私信什么 → 发出去。
- 私信用 Private Reply，客户回私信后就进入收件箱，由 Messenger 自动回复接着聊
- 同一个人在同一条帖子下只私信一次；没有 AI 时，只回复顶层评论，每人每帖只公开回复一次
- 主页自己的评论（包括本系统发的回复）一律忽略，避免自己回自己
"""
import logging

from . import ai, db, facebook

log = logging.getLogger("autopost.comments")

STATUS_LABEL = {"new": "处理中", "replied": "已回复", "skipped": "忽略", "human": "待人工", "failed": "失败"}


def handle_change(page_id: str, value: dict):
    if value.get("item") != "comment" or value.get("verb") != "add":
        return
    comment_id = str(value.get("comment_id") or "")
    sender = value.get("from") or {}
    from_id = str(sender.get("id") or "")
    if not comment_id or from_id == page_id or db.is_our_reply(comment_id):
        return
    client = db.client_by_page(page_id)
    if not client or not int(client.get("comment_reply") or 0) or not client.get("fb_page_token"):
        return

    post_id = str(value.get("post_id") or "")
    text = (value.get("message") or "").strip()
    row = db.add_comment(client["id"], comment_id, post_id, from_id, sender.get("name") or "", text)
    if row is None:
        return  # Meta 重发的重复事件
    parent = str(value.get("parent_id") or "")
    top_level = not parent or parent == post_id
    _respond(client, row, comment_id, post_id, from_id, sender.get("name") or "", text, top_level)


def _respond(client: dict, row: int, comment_id: str, post_id: str, from_id: str, from_name: str,
             text: str, top_level: bool):
    errors: list[str] = []
    reply = dm = ""
    handoff = False
    by_ai = ai.enabled()
    if by_ai:
        try:
            reply, dm, handoff = ai.comment_reply(client, text or "[评论只有图片或贴纸]",
                                                  db.post_text_by_remote(post_id))
        except ai.AIError as e:
            log.warning("AI 回复评论失败：%s", e)
            errors.append(str(e))
            by_ai = False
    if not by_ai:
        if top_level:
            reply = (client.get("comment_public") or "").strip()
            dm = (client.get("comment_dm") or "").strip()
        if reply and from_id and db.handled_before(client["id"], post_id, from_id, row, "reply"):
            reply = ""
    if dm and from_id and db.handled_before(client["id"], post_id, from_id, row, "dm"):
        dm = ""

    token = client["fb_page_token"]
    sent_reply = sent_dm = ""
    if reply:
        try:
            reply_id = facebook.reply_comment(token, comment_id, reply)
            db.update_comment(row, reply=reply, reply_id=reply_id)
            sent_reply = reply
        except facebook.FacebookError as e:
            errors.append(f"公开回复失败：{e}")
    if dm:
        try:
            psid, mid = facebook.private_reply(token, comment_id, dm)
            db.update_comment(row, dm=dm)
            sent_dm = dm
            if psid:
                _log_dm(client, psid, from_name, text, dm, mid, "ai" if by_ai else "auto")
        except facebook.FacebookError as e:
            errors.append(f"私信失败：{e}")

    if handoff:
        status = "human"
    elif sent_reply or sent_dm:
        status = "replied"
    elif errors:
        status = "failed"
    else:
        status = "skipped"
    db.update_comment(row, status=status, error="；".join(errors))


def _log_dm(client: dict, psid: str, name: str, comment: str, dm: str, mid: str, sender: str):
    """把私信记进收件箱，客户回复时 AI 能看到上下文；回声按 mid 识别为本系统发的。"""
    conv = db.get_or_create_conversation(client["id"], psid)
    if name and not conv.get("customer_name"):
        db.update_conversation(conv["id"], customer_name=name)
    db.add_message(conv["id"], "customer", f"[评论] {comment}" if comment else "[评论]")
    db.add_message(conv["id"], sender, dm, mid or None)
