"""用假的 Facebook / TikTok / AI 接口把整条流程跑一遍。运行：pytest -q"""
import json
import os
import tempfile

os.environ["DATA_DIR"] = tempfile.mkdtemp()
os.environ["ADMIN_PASSWORD"] = "test-pass"
os.environ["AUTOPOST_NO_SCHEDULER"] = "1"
os.environ["PUBLIC_BASE_URL"] = "https://post.example.com"
os.environ["TIKTOK_CLIENT_KEY"] = "ck"
os.environ["TIKTOK_CLIENT_SECRET"] = "cs"
os.environ["AI_BASE_URL"] = "https://ai.example.com/v1"
os.environ["AI_API_KEY"] = "k"
os.environ["AI_MODEL"] = "m"
os.environ["FB_APP_SECRET"] = "appsecret"
os.environ["FB_VERIFY_TOKEN"] = "verify-me"
os.environ["FB_APP_ID"] = "999"

import httpx  # noqa: E402
import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import hashlib  # noqa: E402
import hmac  # noqa: E402
import urllib.parse  # noqa: E402

from app import ai, db, http, media, publisher, studio, tiktok, workshop  # noqa: E402
from app import main as main_mod  # noqa: E402
from app.main import app  # noqa: E402

main_mod.kick = lambda: None  # 测试里手动调用 run_due，避免后台线程抢锁
studio.start = lambda post_id, job: job()  # 剪辑同步执行
workshop.start = lambda pack_id, job: job()  # 内容工坊同步执行
media.SIZE = (270, 480)  # 测试里剪小视频，快一点

AUTH = ("admin", "test-pass")
calls: list[httpx.Request] = []
fail_fb = {"on": False}
sent_msgs: list[dict] = []
comment_replies: list[tuple[str, str]] = []
reel_calls: list[dict] = []
reel_uploads: list[tuple] = []
pack_asks: list[dict] = []
pack_mode = {"vision": True, "garbage": False}
PACK_OUT = {
    "understanding": "图里是一杯芒果冰沙，价格表写着 25,000 kip",
    "missing": ["活动截止日期"],
    "facebook": [{"angle": "讲产品", "text": "这杯芒果冰沙太顶了\nເຢັນສະບາຍ #万象美食"},
                 {"angle": "讲优惠", "text": "周末买一送一【待补充：截止日期】"}],
    "tiktok": {"hooks": ["万象最解暑的一杯", "25,000 kip 能喝到这个？", "老板疯了"],
               "overlay": ["芒果现切", "买一送一"], "caption": "这杯真的解暑", "hashtags": "#vientiane #laos #芒果",
               "script": [{"time": "0-2s", "shot": "冰沙特写", "say": "万象最解暑的一杯"}], "music": "轻快"},
}


def handler(req: httpx.Request) -> httpx.Response:
    calls.append(req)
    url = str(req.url)
    if "rupload.facebook.com" in url:
        reel_uploads.append((req.headers.get("Authorization"), req.headers.get("file_size"), len(req.read())))
        return httpx.Response(200, json={"success": True})
    if "graph" in url and "facebook.com" in url:
        if fail_fb["on"]:
            return httpx.Response(400, json={"error": {"message": "Invalid token", "code": 190}})
        if req.method == "GET" and "fields=status" in url:
            return httpx.Response(200, json={"status": {"video_status": "ready",
                                  "publishing_phase": {"status": "complete"}}})
        if req.method == "GET":
            return httpx.Response(200, json={"name": "测试主页", "id": "123"})
        if url.endswith("/video_reels"):
            form = urllib.parse.parse_qs(req.read().decode())
            reel_calls.append(form)
            if form["upload_phase"] == ["start"]:
                return httpx.Response(200, json={"video_id": "reel1",
                                      "upload_url": "https://rupload.facebook.com/video-upload/v26.0/reel1"})
            return httpx.Response(200, json={"success": True})
        if url.endswith("/photos"):
            body = req.read()
            if b'name="published"\r\n\r\nfalse' in body:
                return httpx.Response(200, json={"id": f"ph{len(calls)}"})
            return httpx.Response(200, json={"id": "ph1", "post_id": "123_photo"})
        if url.endswith("/videos"):
            return httpx.Response(200, json={"id": "vid1"})
        if url.endswith("/feed"):
            return httpx.Response(200, json={"id": "123_feed"})
        if "/me/messages" in url:
            body = json.loads(req.content)
            sent_msgs.append(body)
            rid = body["recipient"].get("id") or "psid_" + body["recipient"]["comment_id"]
            return httpx.Response(200, json={"recipient_id": rid, "message_id": f"m_out_{len(sent_msgs)}"})
        if url.endswith("/comments") and req.method == "POST":
            body = req.read().decode()
            comment_replies.append((url, urllib.parse.parse_qs(body)["message"][0]))
            return httpx.Response(200, json={"id": f"reply_{len(comment_replies)}"})
        if url.endswith("/subscribed_apps"):
            return httpx.Response(200, json={"success": True})
    if "open.tiktokapis.com" in url:
        if url.endswith("/oauth/token/"):
            return httpx.Response(200, json={"access_token": "tt_new", "refresh_token": "r2",
                                             "expires_in": 86400, "open_id": "oid"})
        if url.endswith("/creator_info/query/"):
            return httpx.Response(200, json={"data": {"creator_username": "shop",
                                  "privacy_level_options": ["SELF_ONLY"]}, "error": {"code": "ok"}})
        if url.endswith("/video/init/"):
            return httpx.Response(200, json={"data": {"publish_id": "pub1",
                                  "upload_url": "https://upload.tiktok.example/u"}, "error": {"code": "ok"}})
        if url.endswith("/content/init/"):
            return httpx.Response(200, json={"data": {"publish_id": "pub2"}, "error": {"code": "ok"}})
        if url.endswith("/status/fetch/"):
            return httpx.Response(200, json={"data": {"status": "PUBLISH_COMPLETE"}, "error": {"code": "ok"}})
    if "upload.tiktok.example" in url:
        return httpx.Response(201)
    if "ai.example.com" in url and "前 2 秒决定一切" in req.content.decode():
        body = json.loads(req.content)
        content = body["messages"][0]["content"]
        pack_asks.append(body)
        if isinstance(content, list) and not pack_mode["vision"]:
            return httpx.Response(400, json={"error": {"message": "model does not support image input"}})
        out = "我看不懂" if pack_mode["garbage"] else "```json\n" + json.dumps(PACK_OUT, ensure_ascii=False) + "\n```"
        return httpx.Response(200, json={"choices": [{"message": {"content": out}}]})
    if "ai.example.com" in url and "短视频运营" in req.content.decode():
        out = {"hook": "周末租 SUV\nເຊົ່າລົດ SUV", "caption": "周末出游就租八万里 #万象租车"}
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(out, ensure_ascii=False)}}]})
    if "ai.example.com" in url and "帖子下面的评论" in req.content.decode():
        msgs = json.loads(req.content)["messages"]
        comment = msgs[-1]["content"]
        if "多少钱" in comment:
            out = {"reply": "已私信您～", "dm": "SUV 的价格请看资料", "handoff": False}
        elif "太差" in comment:
            out = {"reply": "抱歉，我们会尽快联系您", "dm": "", "handoff": True}
        else:
            out = {"reply": "", "dm": "", "handoff": False}
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(out, ensure_ascii=False)}}]})
    if "ai.example.com" in url and "Messenger" in req.content.decode():
        last = json.loads(req.content)["messages"][-1]["content"]
        handoff = "预订" in last
        reply = "好的，工作人员会尽快联系您" if handoff else "您好！我们有 SUV，可以租。"
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(
            {"reply": reply, "handoff": handoff}, ensure_ascii=False)}}]})
    if "ai.example.com" in url:
        content = json.dumps(["帖子一\nໂພສ 1 #租车", "帖子二\nໂພສ 2 #万象"], ensure_ascii=False)
        return httpx.Response(200, json={"choices": [{"message": {"content": "```json\n" + content + "\n```"}}]})
    return httpx.Response(404, json={"error": "unexpected " + url})


http.TRANSPORT = httpx.MockTransport(handler)


@pytest.fixture(scope="module")
def tc():
    with TestClient(app) as c:
        c.auth = AUTH
        yield c


def test_requires_login():
    with TestClient(app) as c:
        assert c.get("/").status_code == 401


def test_full_flow(tc):
    # 添加客户
    r = tc.post("/clients", data={"name": "八万里租车", "description": "万象租车", "languages": "中文, ລາວ",
                                  "tone": "亲切", "fb_page_id": "123", "fb_page_token": "tok"})
    assert r.status_code == 200 and "已添加" in r.text
    cid = db.list_clients()[0]["id"]

    # 保存时自动测试 Facebook 连接
    r = tc.post(f"/clients/{cid}", data={"name": "八万里租车", "fb_page_id": "123"})
    assert "已保存 · 测试主页" in r.text
    assert db.get_client(cid)["fb_page_token"] == "tok"  # Token 留空 = 不修改

    # 文字帖 -> Facebook
    r = tc.post("/posts", data={"client_id": cid, "text": "hello", "platforms": ["facebook"], "action": "publish"})
    assert r.status_code == 200
    publisher.run_due()
    p = db.list_posts()[0]
    assert p["status"] == "done", db.results_for(p["id"])

    # 两张图 -> Facebook + TikTok（未连接 TikTok，应部分成功）
    files = [("files", ("a.jpg", b"\xff\xd8img1", "image/jpeg")), ("files", ("b.png", b"\x89PNGimg", "image/png"))]
    tc.post("/posts", data={"client_id": cid, "text": "两张图", "platforms": ["facebook", "tiktok"],
                            "action": "now"}, files=files)
    publisher.run_due()
    p = db.list_posts()[0]
    res = db.results_for(p["id"])
    assert p["status"] == "partial", res
    assert any(r["platform"] == "facebook" and r["ok"] and r["remote_id"] == "123_feed" for r in res)

    # 连接 TikTok（模拟 OAuth 回调）
    r = tc.get(f"/clients/{cid}/tiktok/connect", follow_redirects=False)
    assert r.status_code == 303 and "tiktok.com" in r.headers["location"]
    state = dict(httpx.URL(r.headers["location"]).params)["state"]
    r = tc.get("/tiktok/callback", params={"state": state, "code": "abc"})
    assert "TikTok 已连接" in r.text
    assert db.get_client(cid)["tt_username"] == "shop"

    # 重试：只重发 TikTok，不重复发 Facebook
    fb_before = sum(1 for c in calls if "facebook.com" in str(c.url))
    tc.post(f"/posts/{p['id']}/retry")
    publisher.run_due()
    p = db.get_post(p["id"])
    assert p["status"] == "done", db.results_for(p["id"])
    assert sum(1 for c in calls if "facebook.com" in str(c.url)) == fb_before
    # 应用未过审核（仅自己可见）+ 发布方式“自动” -> 送到草稿箱
    init = [c for c in calls if str(c.url).endswith("/content/init/")][-1]
    body = json.loads(init.content)
    assert body["post_mode"] == "MEDIA_UPLOAD" and "privacy_level" not in body["post_info"]
    assert body["source_info"]["photo_images"][0].startswith("https://post.example.com/media/")
    assert "草稿箱" in db.results_for(p["id"])[-1]["remote_id"]

    # 发布方式改成“直接发布” -> Direct Post，只能 SELF_ONLY
    db.save_client({"tt_mode": "direct"}, cid)
    tc.post("/posts", data={"client_id": cid, "text": "直接发", "platforms": ["tiktok"], "action": "now"},
            files=[("files", ("c.jpg", b"\xff\xd8img3", "image/jpeg"))])
    publisher.run_due()
    body = json.loads([c for c in calls if str(c.url).endswith("/content/init/")][-1].content)
    assert body["post_mode"] == "DIRECT_POST" and body["post_info"]["privacy_level"] == "SELF_ONLY"
    db.save_client({"tt_mode": "auto"}, cid)

    # 视频 -> 两个平台
    tc.post("/posts", data={"client_id": cid, "text": "视频", "platforms": ["facebook", "tiktok"],
                            "action": "now"}, files=[("files", ("v.mp4", b"0" * 1000, "video/mp4"))])
    publisher.run_due()
    p = db.list_posts()[0]
    assert p["status"] == "done", db.results_for(p["id"])
    put = [c for c in calls if c.method == "PUT"][-1]
    assert put.headers["Content-Range"] == "bytes 0-999/1000"

    # Facebook 出错 -> failed，并记录错误
    fail_fb["on"] = True
    tc.post("/posts", data={"client_id": cid, "text": "坏 token", "platforms": ["facebook"], "action": "now"})
    publisher.run_due()
    p = db.list_posts()[0]
    assert p["status"] == "failed"
    assert "Invalid token" in db.results_for(p["id"])[0]["error"]
    fail_fb["on"] = False

    # 排期到未来 -> 不会被发出
    tc.post("/posts", data={"client_id": cid, "text": "未来", "platforms": ["facebook"],
                            "action": "schedule", "scheduled_at": "2099-01-01T09:00"})
    publisher.run_due()
    tc.post("/posts", data={"client_id": cid, "text": "定时", "platforms": ["facebook"],
                            "action": "publish", "scheduled_at": "2099-01-01T09:00"})
    publisher.run_due()
    assert [x for x in db.list_posts() if x["text"] == "定时"][0]["status"] == "scheduled"
    future = [x for x in db.list_posts() if x["text"] == "未来"][0]
    assert future["status"] == "scheduled" and future["scheduled_at"] == "2099-01-01T02:00:00Z"

    # AI 生成草稿
    r = tc.post("/ai", data={"client_id": cid, "topic": "周末优惠", "count": 2, "platforms": ["facebook"]})
    assert "已生成 2 条草稿" in r.text
    assert sum(1 for x in db.list_posts() if x["status"] == "draft") == 2

    # 页面都能打开
    done_id = [x for x in db.list_posts() if x["status"] == "done"][0]["id"]
    for path in ["/", "/posts/new", f"/posts/{future['id']}", f"/posts/{future['id']}/edit", f"/posts/{done_id}",
                 "/clients", f"/clients/{cid}", "/ai", "/inbox", "/comments", "/assets", "/workshop", "/static/style.css"]:
        assert tc.get(path).status_code == 200, path


def test_validation(tc):
    cid = db.list_clients()[0]["id"]
    r = tc.post("/posts", data={"client_id": cid, "text": "x", "platforms": ["tiktok"], "action": "now"})
    assert "TikTok 必须有视频或图片" in r.text
    r = tc.post("/posts", data={"client_id": cid, "text": "x", "platforms": ["facebook"], "action": "now"},
                files=[("files", ("a.exe", b"x", "application/octet-stream"))])
    assert "不支持的文件类型" in r.text


def test_chunks():
    mb = 1024 * 1024
    assert tiktok._chunks(3 * mb) == (3 * mb, 1)
    size = 150 * mb + 123
    cs, n = tiktok._chunks(size)
    assert cs == 10 * mb and n == 15 and size - cs * (n - 1) < 128 * mb


# ---------------- Messenger 自动回复 ----------------
def _sign(body: bytes) -> str:
    return "sha256=" + hmac.new(b"appsecret", body, hashlib.sha256).hexdigest()


def _send_event(c, event: dict):
    body = json.dumps({"object": "page", "entry": [{"id": "123", "messaging": [event]}]}).encode()
    return c.post("/webhooks/facebook", content=body,
                  headers={"X-Hub-Signature-256": _sign(body), "Content-Type": "application/json"})


def _msg(psid, text, mid):
    return {"sender": {"id": psid}, "recipient": {"id": "123"}, "message": {"mid": mid, "text": text}}


def _echo(psid, text, mid, app_id=None):
    m = {"is_echo": True, "mid": mid, "text": text}
    if app_id:
        m["app_id"] = app_id
    return {"sender": {"id": "123"}, "recipient": {"id": psid}, "message": m}


def _conv(psid):
    return [v for v in db.list_conversations() if v["psid"] == psid][0]


def test_messenger(tc):
    cid = db.list_clients()[0]["id"]
    tc.post(f"/clients/{cid}", data={"name": "八万里租车", "description": "万象租车，有 SUV", "languages": "中文",
                                     "fb_page_id": "123", "auto_reply": "1",
                                     "reply_instructions": "预订要留电话", "away_message": "收到，稍后回复"})
    assert db.get_client(cid)["auto_reply"] == 1
    assert db.get_client(cid)["fb_page_token"] == "tok"  # 留空不覆盖
    assert any(str(c.url).endswith("/subscribed_apps") for c in calls)  # 开自动回复时自动订阅

    with TestClient(app) as anon:  # webhook 不需要登录
        r = anon.get("/webhooks/facebook", params={"hub.mode": "subscribe", "hub.verify_token": "verify-me",
                                                   "hub.challenge": "42"})
        assert r.status_code == 200 and r.text == "42"
        assert anon.get("/webhooks/facebook", params={"hub.mode": "subscribe", "hub.verify_token": "x",
                                                      "hub.challenge": "42"}).status_code == 403
        assert anon.post("/webhooks/facebook", content=b"{}").status_code == 403
        assert anon.get("/inbox").status_code == 401

        # 客户提问 -> AI 回复
        assert _send_event(anon, _msg("u1", "你好，有SUV吗", "m1")).status_code == 200
        assert sent_msgs[-1]["recipient"]["id"] == "u1"
        assert "SUV" in sent_msgs[-1]["message"]["text"]
        conv = _conv("u1")
        assert [m["sender"] for m in db.messages_for(conv["id"])] == ["customer", "ai"]

        # Meta 重发同一条 -> 不重复回复
        n = len(sent_msgs)
        _send_event(anon, _msg("u1", "你好，有SUV吗", "m1"))
        assert len(sent_msgs) == n

        # 本系统消息的回声 -> 忽略，不暂停
        _send_event(anon, _echo("u1", "您好！我们有 SUV，可以租。", "m_out_%d" % n))
        _send_event(anon, _echo("u1", "x", "m_unknown_app", app_id="999"))
        assert not db.get_conversation(conv["id"])["paused_until"]

        # 店主在 Facebook 里亲自回复 -> AI 暂停
        _send_event(anon, _echo("u1", "我是老板，马上给你报价", "m_human"))
        _send_event(anon, _msg("u1", "好的谢谢", "m2"))
        assert len(sent_msgs) == n
        assert [m["sender"] for m in db.messages_for(conv["id"])][-2:] == ["human", "customer"]

        # 交还 AI；客户要预订 -> 过渡回复 + 待人工
        tc.post(f"/inbox/{conv['id']}/resume")
        _send_event(anon, _msg("u1", "我想预订明天的车", "m3"))
        assert "工作人员" in sent_msgs[-1]["message"]["text"]
        conv = db.get_conversation(conv["id"])
        assert conv["needs_human"] == 1 and conv["paused_until"]
        n = len(sent_msgs)
        _send_event(anon, _msg("u1", "在吗", "m4"))
        assert len(sent_msgs) == n

    # 收件箱页面 + 手动回复
    assert "待人工" in tc.get("/inbox").text
    assert "我想预订明天的车" in tc.get(f"/inbox/{conv['id']}").text
    r = tc.post(f"/inbox/{conv['id']}/reply", data={"text": "已帮您预订"})
    assert "已发送" in r.text and sent_msgs[-1]["message"]["text"] == "已帮您预订"
    assert db.get_conversation(conv["id"])["needs_human"] == 0
    assert "AI 自动回复" in tc.get(f"/clients/{cid}").text


def test_away_message_when_ai_off(tc, monkeypatch):
    monkeypatch.setattr(ai, "enabled", lambda: False)
    with TestClient(app) as anon:
        n = len(sent_msgs)
        _send_event(anon, _msg("u2", "ສະບາຍດີ", "a1"))
        assert sent_msgs[-1]["message"]["text"] == "收到，稍后回复" and len(sent_msgs) == n + 1
        _send_event(anon, _msg("u2", "ມີລົດບໍ່", "a2"))
        assert len(sent_msgs) == n + 1  # 12 小时内只发一次


# ---------------- 评论自动回复 ----------------
def _send_change(c, value: dict):
    body = json.dumps({"object": "page", "entry": [{"id": "123", "changes": [
        {"field": "feed", "value": value}]}]}).encode()
    return c.post("/webhooks/facebook", content=body,
                  headers={"X-Hub-Signature-256": _sign(body), "Content-Type": "application/json"})


def _comment(cid_, text, from_id="u9", post_id="123_feed", parent=None, name="小王"):
    v = {"item": "comment", "verb": "add", "comment_id": cid_, "post_id": post_id,
         "parent_id": parent or post_id, "message": text, "from": {"id": from_id, "name": name}}
    return v


def _row(comment_id):
    return [m for m in db.list_comments() if m["comment_id"] == comment_id][0]


def test_comments(tc, monkeypatch):
    cid = db.list_clients()[0]["id"]
    # 本系统发过的帖子，AI 能看到帖子内容
    pid = db.create_post(cid, "八万里 SUV 周末特价", [], ["facebook"], db.now_utc(), "done")
    db.add_result(pid, "facebook", True, "123_suv")

    n_sub = sum(1 for c in calls if str(c.url).endswith("/subscribed_apps"))
    tc.post(f"/clients/{cid}", data={"name": "八万里租车", "description": "万象租车，有 SUV", "fb_page_id": "123",
                                     "auto_reply": "1", "comment_reply": "1"})
    assert db.get_client(cid)["comment_reply"] == 1
    sub = [c for c in calls if str(c.url).endswith("/subscribed_apps")][n_sub:]
    assert sub and b"feed" in sub[-1].read()  # 开了评论回复会订阅 feed

    with TestClient(app) as anon:
        # 问价格 -> 公开回复 + 私信，私信记进收件箱
        n = len(sent_msgs)
        _send_change(anon, _comment("123_suv_c1", "多少钱一天？", post_id="123_suv"))
        ai_req = [c for c in calls if "ai.example.com" in str(c.url)][-1]
        assert "八万里 SUV 周末特价" in json.loads(ai_req.content)["messages"][0]["content"]
        assert comment_replies[-1] == ("https://graph.facebook.com/v26.0/123_suv_c1/comments", "已私信您～")
        assert sent_msgs[-1]["recipient"] == {"comment_id": "123_suv_c1"} and len(sent_msgs) == n + 1
        row = _row("123_suv_c1")
        assert row["status"] == "replied" and row["dm"] and row["reply_id"] == f"reply_{len(comment_replies)}"
        conv = _conv("psid_123_suv_c1")
        assert conv["customer_name"] == "小王"
        assert [m["sender"] for m in db.messages_for(conv["id"])] == ["customer", "ai"]

        # Meta 重发 -> 不重复
        k = len(comment_replies)
        _send_change(anon, _comment("123_suv_c1", "多少钱一天？", post_id="123_suv"))
        assert len(comment_replies) == k

        # 同一个人在同一帖子再问 -> 还可以公开回复，但不再私信
        _send_change(anon, _comment("123_suv_c2", "多少钱？带司机呢", post_id="123_suv"))
        assert len(comment_replies) == k + 1 and len(sent_msgs) == n + 1
        assert _row("123_suv_c2")["status"] == "replied" and not _row("123_suv_c2")["dm"]

        # 主页自己的评论、本系统发出的回复 -> 忽略
        _send_change(anon, _comment("123_suv_c3", "多少钱", from_id="123"))
        _send_change(anon, {**_comment(f"reply_{k + 1}", "已私信您～"), "from": {}})
        assert len(comment_replies) == k + 1
        assert not [m for m in db.list_comments() if m["comment_id"] in ("123_suv_c3", f"reply_{k + 1}")]

        # 点赞类 -> 忽略；投诉 -> 礼貌回复 + 待人工
        _send_change(anon, _comment("123_feed_c4", "👍", from_id="u10"))
        assert _row("123_feed_c4")["status"] == "skipped" and len(comment_replies) == k + 1
        _send_change(anon, _comment("123_feed_c5", "服务太差了", from_id="u11"))
        assert _row("123_feed_c5")["status"] == "human" and len(sent_msgs) == n + 1

        # 删除、编辑评论 -> 不处理
        _send_change(anon, {**_comment("123_feed_c6", "多少钱", from_id="u12"), "verb": "edited"})
        assert not [m for m in db.list_comments() if m["comment_id"] == "123_feed_c6"]

        # 没有 AI：用固定话术，只回顶层评论，每人每帖一次
        monkeypatch.setattr(ai, "enabled", lambda: False)
        tc.post(f"/clients/{cid}", data={"name": "八万里租车", "fb_page_id": "123", "auto_reply": "1",
                                         "comment_reply": "1", "comment_public": "已私信",
                                         "comment_dm": "您好，价格表发您"})
        k, n = len(comment_replies), len(sent_msgs)
        _send_change(anon, _comment("123_feed_c7", "ລາຄາເທົ່າໃດ", from_id="u20"))
        assert comment_replies[-1][1] == "已私信" and sent_msgs[-1]["message"]["text"] == "您好，价格表发您"
        _send_change(anon, _comment("123_feed_c8", "还有吗", from_id="u20"))
        _send_change(anon, _comment("123_feed_c9", "回复别人", from_id="u21", parent="123_feed_c7"))
        assert len(comment_replies) == k + 1 and len(sent_msgs) == n + 1
        assert _row("123_feed_c8")["status"] == "skipped" and _row("123_feed_c9")["status"] == "skipped"

        # Facebook 出错 -> 失败并记录原因
        fail_fb["on"] = True
        _send_change(anon, _comment("123_feed_c10", "多少钱", from_id="u30"))
        fail_fb["on"] = False
        assert _row("123_feed_c10")["status"] == "failed" and "Invalid token" in _row("123_feed_c10")["error"]

        # 关掉评论回复 -> 不再处理
        tc.post(f"/clients/{cid}", data={"name": "八万里租车", "fb_page_id": "123", "auto_reply": "1"})
        _send_change(anon, _comment("123_feed_c11", "多少钱", from_id="u40"))
        assert not [m for m in db.list_comments() if m["comment_id"] == "123_feed_c11"]

    page = tc.get("/comments").text
    assert "多少钱一天？" in page and "待人工" in page and "已回复" in page
    assert "AI 回复评论" in tc.get(f"/clients/{cid}").text  # 模板里的 ai_enabled 不受 monkeypatch 影响


# ---------------- 素材库 + 自动剪辑 + Reels ----------------
def _make_media(tmp):
    import subprocess
    files = {}
    for name, args in {
        "tall.jpg": ["-f", "lavfi", "-i", "smptebars=s=600x800", "-frames:v", "1"],
        "wide.png": ["-f", "lavfi", "-i", "testsrc=s=800x450", "-frames:v", "1"],
        "clip.mp4": ["-f", "lavfi", "-i", "testsrc2=s=360x640:d=3:r=25", "-c:v", "libx264", "-pix_fmt", "yuv420p"],
        "song.mp3": ["-f", "lavfi", "-i", "sine=f=330:d=2"],
    }.items():
        subprocess.run(["ffmpeg", "-y", "-v", "error", *args, str(tmp / name)], check=True)
        files[name] = (tmp / name).read_bytes()
    return files


def _newest():
    return db.get_post(max(p["id"] for p in db.list_posts()))


@pytest.mark.skipif(not media.available(), reason="没有 ffmpeg")
def test_assets_video_reels(tc, tmp_path):
    cid = db.list_clients()[0]["id"]
    files = _make_media(tmp_path)
    from app import config
    before = {f.name for f in config.MEDIA_DIR.iterdir() if f.is_file()}

    # 上传素材：登记尺寸、时长，生成缩略图；坏文件报错并删除
    r = tc.post("/assets/upload", data={"client_id": cid}, files=[
        ("files", ("tall.jpg", files["tall.jpg"], "image/jpeg")),
        ("files", ("wide.png", files["wide.png"], "image/png")),
        ("files", ("clip.mp4", files["clip.mp4"], "video/mp4")),
        ("files", ("bad.jpg", b"not an image", "image/jpeg"))])
    assert "已上传 3 个" in r.text
    assets = db.list_assets(cid)
    assert sorted(a["kind"] for a in assets) == ["image", "image", "video"]
    clip = [a for a in assets if a["kind"] == "video"][0]
    assert (clip["width"], clip["height"]) == (360, 640) and abs(clip["duration"] - 3) < 0.2
    assert all((config.MEDIA_DIR / studio.thumb_name(a["file"])).exists() for a in assets)
    new = {f.name for f in config.MEDIA_DIR.iterdir() if f.is_file()} - before
    assert new == {a["file"] for a in assets}  # bad.jpg 被删了

    tc.post("/music/upload", data={"client_id": cid}, files=[("files", ("my song.mp3", files["song.mp3"], "audio/mpeg"))])
    assert studio.list_music() and "my song" in tc.get(f"/assets?client_id={cid}").text

    # 自动挑素材剪视频 -> 草稿：竖屏 mp4，文案来自 AI，素材记一次使用
    r = tc.post("/assets/video", data={"client_id": cid})
    assert "剪辑中" in r.text
    post = _newest()
    assert post["status"] == "draft", db.results_for(post["id"])
    assert post["text"].startswith("周末出游") and post["platforms"] == ["facebook_reel", "tiktok"]
    video = config.MEDIA_DIR / post["media"][0]
    info = media.probe(video)
    assert (info["width"], info["height"]) == (270, 480) and 3 <= info["duration"] <= 16
    assert all(a["uses"] == 1 for a in db.list_assets(cid))

    # 只选一张图 -> 也能剪（至少 3 秒）
    one = [a for a in db.list_assets(cid) if a["file"].endswith(".jpg")][0]
    tc.post("/assets/video", data={"client_id": cid, "asset_ids": [one["id"]]})
    p2 = _newest()
    assert p2["status"] == "draft" and media.probe(config.MEDIA_DIR / p2["media"][0])["duration"] >= 3

    # 发 FB Reels：start -> 上传 -> finish（带文案）
    r = tc.post(f"/posts/{post['id']}", data={"client_id": cid, "text": post["text"], "platforms": ["facebook_reel"],
                                              "action": "now", "keep_media": post["media"]})
    publisher.run_due()
    p = db.get_post(post["id"])
    assert p["status"] == "done", db.results_for(post["id"])
    assert [c["upload_phase"][0] for c in reel_calls[-2:]] == ["start", "finish"]
    assert reel_calls[-1]["description"] == [post["text"]] and reel_calls[-1]["video_state"] == ["PUBLISHED"]
    assert reel_uploads[-1] == ("OAuth tok", str(video.stat().st_size), video.stat().st_size)

    # Reels 只能发一个视频；不能和普通 Facebook 同时选
    r = tc.post("/posts", data={"client_id": cid, "text": "x", "platforms": ["facebook_reel"], "action": "now"},
                files=[("files", ("a.jpg", files["tall.jpg"], "image/jpeg"))])
    assert "FB Reels 只能发一个竖屏视频" in r.text
    r = tc.post("/posts", data={"client_id": cid, "text": "x", "platforms": ["facebook", "facebook_reel"],
                                "action": "draft"})
    assert "选一个" in r.text

    # 剪辑失败 -> 帖子失败并记下原因，不能“重试”
    orig = media.make_reel
    media.make_reel = lambda *a, **k: (_ for _ in ()).throw(media.MediaError("坏了"))
    try:
        tc.post("/assets/video", data={"client_id": cid})
    finally:
        media.make_reel = orig
    bad = _newest()
    assert bad["status"] == "failed" and db.results_for(bad["id"])[0]["platform"] == "render"
    assert "剪辑失败" in tc.post(f"/posts/{bad['id']}/retry").text
    assert "坏了" in tc.get("/").text and tc.get(f"/posts/{bad['id']}").status_code == 200

    # 删除素材连同文件和缩略图
    tc.post(f"/assets/{one['id']}/delete", data={"client_id": cid})
    assert not (config.MEDIA_DIR / one["file"]).exists()
    assert not (config.MEDIA_DIR / studio.thumb_name(one["file"])).exists()


def test_text_layout():
    if not media.fonts_ready():
        pytest.skip("没有字体")
    lines = media.wrap("ເຊົ່າລົດ SUV ລາຄາພິເສດທ້າຍອາທິດນີ້ ສຳລັບລູກຄ້າໃໝ່", 60, 500)
    assert len(lines) > 1
    # 断行不会把元音/声调符号和前面的字母拆开
    import unicodedata
    assert not any(unicodedata.category(line[0]).startswith("M") for line in lines)
    assert "".join(lines).replace(" ", "") == "ເຊົ່າລົດ SUV ລາຄາພິເສດທ້າຍອາທິດນີ້ ສຳລັບລູກຄ້າໃໝ່".replace(" ", "")


# ---------------- 连接状态 ----------------
def test_connection_status(tc):
    from app import connections
    r = tc.post("/clients", data={"name": "新店"})
    cid = [c for c in db.list_clients() if c["name"] == "新店"][0]["id"]
    page = tc.get("/clients").text
    assert "Facebook 未连接" in page and "TikTok 未连接" in page

    # 填了主页 -> 保存时检查 -> 已连接 · 主页名
    r = tc.post(f"/clients/{cid}", data={"name": "新店", "fb_page_id": "123", "fb_page_token": "tok"})
    c = db.get_client(cid)
    assert c["fb_status"] == "ok" and c["fb_page_name"] == "测试主页" and c["fb_checked_at"]
    assert "已连接 · 测试主页" in tc.get(f"/clients/{cid}").text

    # token 失效 -> 检查连接 -> 连接失败 + 原因
    fail_fb["on"] = True
    r = tc.post(f"/clients/{cid}/check")
    fail_fb["on"] = False
    assert "Facebook 连接失败" in r.text and "Invalid token" in r.text
    assert db.get_client(cid)["fb_status"] == "error"
    assert "Facebook 连接失败" in tc.get("/clients").text

    # 恢复后再检查 -> 正常
    tc.post(f"/clients/{cid}/check")
    assert db.get_client(cid)["fb_status"] == "ok"

    # TikTok：未过审核只能 SELF_ONLY -> 仅自己可见
    r = tc.get(f"/clients/{cid}/tiktok/connect", follow_redirects=False)
    state = dict(httpx.URL(r.headers["location"]).params)["state"]
    r = tc.get("/tiktok/callback", params={"state": state, "code": "abc"})
    assert "仅自己可见" in r.text
    assert db.get_client(cid)["tt_status"] == "limited"
    assert "仅自己可见 · @shop" in tc.get(f"/clients/{cid}").text

    # 发布时 token 失效 -> 立即标记连接失败；发布成功 -> 恢复正常
    fail_fb["on"] = True
    tc.post("/posts", data={"client_id": cid, "text": "x", "platforms": ["facebook"], "action": "now"})
    publisher.run_due()
    fail_fb["on"] = False
    assert db.get_client(cid)["fb_status"] == "error"
    tc.post("/posts", data={"client_id": cid, "text": "y", "platforms": ["facebook"], "action": "now"})
    publisher.run_due()
    assert db.get_client(cid)["fb_status"] == "ok"

    # 断开 TikTok -> 未连接；定时检查全部店铺不报错
    tc.post(f"/clients/{cid}/tiktok/disconnect")
    assert db.get_client(cid)["tt_status"] == ""
    connections.check_all()
    assert db.get_client(cid)["fb_status"] == "ok"
    tc.post(f"/clients/{cid}/delete")


# ---------------- 自动运营 ----------------
@pytest.mark.skipif(not media.available(), reason="没有 ffmpeg")
def test_autopilot(tc, tmp_path):
    from datetime import datetime, timezone
    from app import autopilot
    files = _make_media(tmp_path)
    tc.post("/clients", data={"name": "自动店"})
    cid = [c for c in db.list_clients() if c["name"] == "自动店"][0]["id"]

    # 时间格式不对 -> 不保存
    r = tc.post(f"/clients/{cid}", data={"name": "自动店", "autopilot": "1", "auto_times": "25:00"})
    assert "时间格式不对" in r.text and not db.get_client(cid)["autopilot"]

    # 开了自动运营但没连接账号 / 素材不够 -> 不安排，并说明原因
    tc.post(f"/clients/{cid}", data={"name": "自动店", "autopilot": "1", "auto_times": "11:45, 19:30"})
    assert db.get_client(cid)["auto_note"] == "没有正常连接的账号"
    tc.post(f"/clients/{cid}", data={"name": "自动店", "fb_page_id": "123", "fb_page_token": "tok",
                                     "autopilot": "1", "auto_times": "11:45, 19:30"})
    assert db.get_client(cid)["auto_note"].startswith("素材不够")
    assert "素材不够" in tc.get("/clients").text

    tc.post("/assets/upload", data={"client_id": cid}, files=[
        ("files", ("tall.jpg", files["tall.jpg"], "image/jpeg")),
        ("files", ("wide.png", files["wide.png"], "image/png")),
        ("files", ("clip.mp4", files["clip.mp4"], "video/mp4"))])

    # 万象时间 10:00 -> 未来 36 小时：今天 11:45、19:30，明天 11:45、19:30
    now = datetime(2026, 3, 1, 3, 0, tzinfo=timezone.utc)
    client = db.get_client(cid)
    assert autopilot.upcoming_slots(client, now) == [
        "2026-03-01T04:45:00Z", "2026-03-01T12:30:00Z", "2026-03-02T04:45:00Z", "2026-03-02T12:30:00Z"]
    assert autopilot.plan(client, now) == 4
    posts = [p for p in db.list_posts(client_id=cid) if p["source"] == "auto"]
    assert len(posts) == 4 and all(p["status"] == "scheduled" and p["media"] for p in posts)
    assert all(p["platforms"] == ["facebook_reel"] for p in posts)  # 只连了 Facebook
    assert len({p["topic"] for p in posts}) == 4  # 内容方向轮换
    assert db.get_client(cid)["auto_note"] == ""
    assert "自动" in tc.get(f"/?client_id={cid}").text

    # 再跑一次不重复；删掉一条也不会补回来
    assert autopilot.plan(db.get_client(cid), now) == 0
    tc.post(f"/posts/{posts[0]['id']}/delete")
    assert autopilot.plan(db.get_client(cid), now) == 0

    # 自己写的内容方向会被用上；时间到了就发 FB Reels
    db.save_client({"auto_topics": "只讲 SUV"}, cid)
    later = datetime(2026, 3, 2, 13, 0, tzinfo=timezone.utc)
    assert autopilot.plan(db.get_client(cid), later) == 2
    assert {p["topic"] for p in db.list_posts(client_id=cid) if p["source"] == "auto"} >= {"只讲 SUV"}
    publisher.run_due()
    auto = [p for p in db.list_posts(client_id=cid) if p["source"] == "auto" and p["scheduled_at"] < db.now_utc()]
    assert auto and all(p["status"] == "done" for p in auto), [db.results_for(p["id"]) for p in auto]

    # 关掉 -> 不再安排
    tc.post(f"/clients/{cid}", data={"name": "自动店", "fb_page_id": "123", "auto_times": "11:45, 19:30"})
    assert autopilot.plan(db.get_client(cid), datetime(2026, 3, 5, 3, 0, tzinfo=timezone.utc)) == 0
    tc.post(f"/clients/{cid}/delete")


def test_workshop(tc, tmp_path):
    from PIL import Image
    cid = db.save_client({"name": "冰沙店", "description": "芒果冰沙 25,000 kip", "languages": "中文, ລາວ"})
    img = tmp_path / "shot.jpg"
    Image.new("RGB", (2000, 1500), "orange").save(img)

    # 上传截图 + 说明 → AI 看到图片，两个平台的内容都有；图片进素材库
    pack_asks.clear()
    r = tc.post("/workshop", data={"client_id": cid, "note": "周末买一送一"},
                files=[("files", ("shot.jpg", img.read_bytes(), "image/jpeg"))])
    assert r.status_code == 200 and "/workshop/" in str(r.url)
    pack = db.list_packs(cid)[0]
    assert pack["status"] == "done" and pack["vision"] == 1 and len(pack["asset_ids"]) == 1
    assert db.count_assets(cid) == 1
    parts = pack_asks[0]["messages"][0]["content"]
    assert parts[1]["image_url"]["url"].startswith("data:image/jpeg;base64,")
    assert "周末买一送一" in parts[0]["text"] and "1 张照片/截图" in parts[0]["text"]
    page = tc.get(f"/workshop/{pack['id']}").text
    for s in ["这杯芒果冰沙太顶了", "讲优惠", "老板疯了", "冰沙特写", "#vientiane", "活动截止日期"]:
        assert s in page
    assert "模型没看图" not in page
    assert "周末买一送一" in tc.get(f"/workshop?client_id={cid}").text

    # 存为草稿：FB 带图片，用改过的文字；TikTok 有图就放图
    r = tc.post(f"/workshop/{pack['id']}/draft", data={"platform": "facebook", "text": "改过的文案"})
    post = _newest()
    assert post["status"] == "draft" and post["platforms"] == ["facebook"] and post["text"] == "改过的文案"
    assert post["media"] == [db.get_assets(pack["asset_ids"])[0]["file"]] and post["source"] == "workshop"
    tc.post(f"/workshop/{pack['id']}/draft", data={"platform": "tiktok", "text": workshop.tiktok_text(PACK_OUT["tiktok"])})
    assert _newest()["platforms"] == ["tiktok"] and "#laos" in _newest()["text"]

    # 重写：意见和上一版都交给 AI；勾“记住”存进店铺的文案要求，以后的提示词都带上
    pack_asks.clear()
    r = tc.post(f"/workshop/{pack['id']}/redo", data={"feedback": "少用感叹号", "remember": "1"})
    assert "已记住" in r.text
    prompt = pack_asks[0]["messages"][0]["content"][0]["text"]
    assert "少用感叹号" in prompt and "上一版" in prompt and "这杯芒果冰沙太顶了" in prompt
    assert db.get_client(cid)["style_notes"] == "少用感叹号"
    tc.post(f"/workshop/{pack['id']}/redo", data={"feedback": "少用感叹号", "remember": "1"})
    assert db.get_client(cid)["style_notes"] == "少用感叹号"  # 不重复记
    assert "少用感叹号" in tc.get(f"/clients/{cid}").text

    # 模型不支持图片：自动只用文字再试一次，页面标出来
    pack_mode["vision"] = False
    pack_asks.clear()
    r = tc.post("/workshop", data={"client_id": cid, "asset_ids": pack["asset_ids"], "note": "再写一版"})
    p2 = db.list_packs(cid)[0]
    assert p2["status"] == "done" and p2["vision"] == 0 and len(pack_asks) == 2
    assert isinstance(pack_asks[1]["messages"][0]["content"], str)
    assert "模型没看图" in r.text
    pack_mode["vision"] = True

    # AI 胡说：失败并写明原因；什么都没给不让生成
    pack_mode["garbage"] = True
    r = tc.post("/workshop", data={"client_id": cid, "note": "试试"})
    p3 = db.list_packs(cid)[0]
    assert p3["status"] == "failed" and "不是 JSON" in p3["error"] and "不是 JSON" in r.text
    pack_mode["garbage"] = False
    r = tc.post("/workshop", data={"client_id": cid, "note": " "})
    assert "给点素材" in r.text

    # 删除
    tc.post(f"/workshop/{p3['id']}/delete")
    assert db.get_pack(p3["id"]) is None


@pytest.mark.skipif(not media.available(), reason="没有 ffmpeg")
def test_workshop_video_frames(tmp_path):
    files = _make_media(tmp_path)
    frames = media.ai_frames(tmp_path / "clip.mp4", 3.0, 3)
    assert len(frames) == 3 and all(f[:2] == b"\xff\xd8" for f in frames)
    video = {"kind": "video", "file": str(tmp_path / "clip.mp4"), "duration": 3.0}
    photo = {"kind": "image", "file": str(tmp_path / "tall.jpg"), "duration": 0}
    images, problems = workshop.images_for([video] * 4 + [photo])
    assert len(images) == workshop.MAX_IMAGES and not problems
    assert workshop.describe([video, photo]) == "1 张照片/截图，1 段视频（3 秒）"
    assert files
