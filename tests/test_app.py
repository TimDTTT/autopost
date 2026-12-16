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

from app import ai, db, http, publisher, tiktok  # noqa: E402
from app import main as main_mod  # noqa: E402
from app.main import app  # noqa: E402

main_mod.kick = lambda: None  # 测试里手动调用 run_due，避免后台线程抢锁

AUTH = ("admin", "test-pass")
calls: list[httpx.Request] = []
fail_fb = {"on": False}
sent_msgs: list[dict] = []


def handler(req: httpx.Request) -> httpx.Response:
    calls.append(req)
    url = str(req.url)
    if "graph" in url and "facebook.com" in url:
        if fail_fb["on"]:
            return httpx.Response(400, json={"error": {"message": "Invalid token", "code": 190}})
        if req.method == "GET":
            return httpx.Response(200, json={"name": "测试主页", "id": "123"})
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
            return httpx.Response(200, json={"recipient_id": body["recipient"]["id"],
                                             "message_id": f"m_out_{len(sent_msgs)}"})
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
    init = [c for c in calls if str(c.url).endswith("/content/init/")][-1]
    body = json.loads(init.content)
    assert body["post_info"]["privacy_level"] == "SELF_ONLY"
    assert body["source_info"]["photo_images"][0].startswith("https://post.example.com/media/")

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
                 "/clients", f"/clients/{cid}", "/ai", "/inbox", "/static/style.css"]:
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
