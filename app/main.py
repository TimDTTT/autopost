"""网页后台 + 定时任务 + Messenger webhook。

启动：uvicorn app.main:app --host 0.0.0.0 --port 8000
页面：/ 帖子  /posts/{id} 单条帖子  /workshop 文案（内容工坊）  /assets 素材  /inbox 收件箱  /comments 评论  /clients 店铺  /ai AI 生成
"""
import json
import logging
import os
import secrets
import threading
import urllib.parse
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from apscheduler.schedulers.background import BackgroundScheduler
from fastapi import BackgroundTasks, Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import (ai, autopilot, comments, config, connections, db, facebook, media, messenger, publisher, studio, tiktok,
               workshop)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("autopost")
logging.getLogger("apscheduler").setLevel(logging.WARNING)

HERE = Path(__file__).parent
db.init()

# ---------------------------------------------------------------- auth
security = HTTPBasic(auto_error=False)
PUBLIC_PATHS = ("/webhooks/", "/static/")  # Meta 回调靠签名校验；样式表公开


def require_login(request: Request, cred: HTTPBasicCredentials | None = Depends(security)):
    if request.url.path.startswith(PUBLIC_PATHS):
        return
    if not config.ADMIN_PASSWORD:
        raise HTTPException(503, "请先在 .env 里设置 ADMIN_PASSWORD")
    if cred is None:
        raise HTTPException(401, "请登录", headers={"WWW-Authenticate": "Basic"})
    ok_user = secrets.compare_digest(cred.username.encode(), config.ADMIN_USER.encode())
    ok_pass = secrets.compare_digest(cred.password.encode(), config.ADMIN_PASSWORD.encode())
    if not (ok_user and ok_pass):
        raise HTTPException(401, "用户名或密码错误", headers={"WWW-Authenticate": "Basic"})


# ---------------------------------------------------------------- app
@asynccontextmanager
async def lifespan(_app):
    sched = None
    if os.environ.get("AUTOPOST_NO_SCHEDULER") != "1":
        sched = BackgroundScheduler(timezone="UTC")
        sched.add_job(publisher.run_due, "interval", seconds=config.POLL_SECONDS,
                      max_instances=1, coalesce=True, next_run_time=datetime.now(timezone.utc))
        sched.add_job(connections.check_all, "interval", hours=6, max_instances=1, coalesce=True,
                      next_run_time=datetime.now(timezone.utc))
        sched.add_job(autopilot.run, "interval", hours=1, max_instances=1, coalesce=True,
                      next_run_time=datetime.now(timezone.utc) + timedelta(minutes=2))
        sched.start()
        log.info("scheduler started, every %ss", config.POLL_SECONDS)
    yield
    if sched:
        sched.shutdown(wait=False)


app = FastAPI(title="AutoPost", lifespan=lifespan, dependencies=[Depends(require_login)],
              docs_url=None, redoc_url=None, openapi_url=None)
# 媒体文件公开访问（TikTok 图片帖要从这里拉图）；文件名随机，猜不到
app.mount("/media", StaticFiles(directory=str(config.MEDIA_DIR)), name="media")
app.mount("/static", StaticFiles(directory=str(HERE / "static")), name="static")

STATUS_LABEL = {"draft": "草稿", "rendering": "剪辑中", "scheduled": "待发布", "posting": "发布中",
                "done": "已发布", "partial": "部分失败", "failed": "失败"}
RESULT_LABEL = {**publisher.PLATFORMS, "render": "剪辑"}


# ---------------------------------------------------------------- helpers
def to_local(utc_str: str | None) -> str:
    if not utc_str:
        return ""
    dt = datetime.strptime(utc_str, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    return dt.astimezone(config.TIMEZONE).strftime("%Y-%m-%d %H:%M")


def to_short(utc_str: str | None) -> str:
    """今天只显示时间，今年显示月日，否则显示完整日期。"""
    full = to_local(utc_str)
    if not full:
        return ""
    today = datetime.now(config.TIMEZONE).strftime("%Y-%m-%d")
    if full.startswith(today):
        return full[11:]
    if full[:4] == today[:4]:
        return full[5:]
    return full[:10]


def local_input(utc_str: str | None) -> str:
    return to_local(utc_str).replace(" ", "T")


def to_utc(local_str: str) -> str | None:
    local_str = (local_str or "").strip()
    if not local_str:
        return None
    dt = datetime.fromisoformat(local_str).replace(tzinfo=config.TIMEZONE)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def is_video(name: str) -> bool:
    return Path(name).suffix.lower() in publisher.VIDEO_EXT


def messenger_ready() -> bool:
    return bool(config.FB_APP_SECRET and config.FB_VERIFY_TOKEN)


def tiktok_ready() -> bool:
    return bool(config.TIKTOK_CLIENT_KEY and config.PUBLIC_BASE_URL)


templates = Jinja2Templates(directory=str(HERE / "templates"))
templates.env.filters.update(localtime=to_local, short=to_short)
templates.env.globals.update(
    STATUS_LABEL=STATUS_LABEL, PLATFORMS=publisher.PLATFORMS, local_input=local_input, is_video=is_video,
    ai_enabled=ai.enabled, needs_human_count=db.count_needs_human, is_paused=messenger.is_paused,
    messenger_ready=messenger_ready, tiktok_ready=tiktok_ready, COMMENT_LABEL=comments.STATUS_LABEL,
    RESULT_LABEL=RESULT_LABEL, thumb_name=studio.thumb_name, CONN_LABEL=connections.LABEL, CONN_CSS=connections.CSS,
    DEFAULT_TOPICS=autopilot.DEFAULT_TOPICS, tiktok_mode=publisher.tiktok_mode,
)


def render(request: Request, name: str, **ctx):
    ctx.setdefault("msg", request.query_params.get("msg", ""))
    ctx.setdefault("err", request.query_params.get("err", ""))
    return templates.TemplateResponse(request, name, ctx)


def redirect(path: str, msg: str = "", err: str = ""):
    q = {k: v for k, v in (("msg", msg), ("err", err)) if v}
    sep = "&" if "?" in path else "?"
    return RedirectResponse(path + (sep + urllib.parse.urlencode(q) if q else ""), status_code=303)


def kick():
    """立即在后台跑一次发布，不用等下一轮定时。"""
    threading.Thread(target=publisher.run_due, daemon=True).start()


async def save_uploads(files: list[UploadFile]) -> list[str]:
    names = []
    limit = config.MAX_UPLOAD_MB * 1024 * 1024
    for f in files or []:
        if not f or not f.filename:
            continue
        ext = Path(f.filename).suffix.lower()
        if ext not in publisher.IMAGE_EXT | publisher.VIDEO_EXT:
            raise ValueError(f"不支持的文件类型：{f.filename}")
        name = f"{uuid.uuid4().hex}{ext}"
        dest = config.MEDIA_DIR / name
        size = 0
        with dest.open("wb") as out:
            while chunk := await f.read(1024 * 1024):
                size += len(chunk)
                if size > limit:
                    out.close()
                    dest.unlink(missing_ok=True)
                    raise ValueError(f"文件超过 {config.MAX_UPLOAD_MB}MB：{f.filename}")
                out.write(chunk)
        names.append(name)
    return names


def validate_media(names: list[str]):
    videos = [n for n in names if is_video(n)]
    if len(videos) > 1:
        raise ValueError("一条帖子只能放一个视频")
    if videos and len(names) > 1:
        raise ValueError("视频和图片不能放在同一条帖子里")
    if len(names) > 10:
        raise ValueError("一条帖子最多 10 张图片")


# ---------------------------------------------------------------- posts
@app.get("/", response_class=HTMLResponse)
def index(request: Request, client_id: int | None = None):
    posts = db.list_posts(client_id=client_id)
    for p in posts:
        p["errors"] = [r for r in db.results_for(p["id"]) if not r["ok"]] if p["status"] in ("failed", "partial") else []
    return render(request, "index.html", posts=posts, clients=db.list_clients(), client_id=client_id)


@app.get("/posts/new", response_class=HTMLResponse)
def new_post(request: Request, client_id: int | None = None):
    clients = db.list_clients()
    if not clients:
        return redirect("/clients", err="先添加一个店铺")
    post = {"id": None, "client_id": client_id or clients[0]["id"], "text": "", "media": [],
            "platforms": ["facebook"], "scheduled_at": None, "status": "draft"}
    return render(request, "post.html", post=post, clients=clients, results=[])


@app.get("/posts/{post_id}", response_class=HTMLResponse)
@app.get("/posts/{post_id}/edit", response_class=HTMLResponse, include_in_schema=False)
def view_post(request: Request, post_id: int):
    post = db.get_post(post_id)
    if not post:
        raise HTTPException(404)
    return render(request, "post.html", post=post, clients=db.list_clients(), results=db.results_for(post_id))


async def _save_post(post_id: int | None, client_id: int, text: str, platforms: list[str],
                     scheduled_at: str, action: str, files: list[UploadFile], keep_media: list[str]) -> str:
    """action: draft / publish（有时间=定时，没时间=立即）/ schedule / now。返回状态。"""
    platforms = [p for p in platforms if p in publisher.PLATFORMS]
    when = to_utc(scheduled_at)
    if action == "publish":
        action = "schedule" if when else "now"
    if action == "schedule" and not when:
        raise ValueError("请选择发布时间")

    new_media = await save_uploads(files)
    media = [m for m in keep_media if (config.MEDIA_DIR / m).exists()] + new_media
    validate_media(media)
    if "facebook" in platforms and "facebook_reel" in platforms:
        raise ValueError("Facebook 和 FB Reels 选一个")
    if action != "draft":
        if not platforms:
            raise ValueError("请选择 Facebook 或 TikTok")
        if "tiktok" in platforms and not media:
            raise ValueError("TikTok 必须有视频或图片")
        if "facebook_reel" in platforms and not (len(media) == 1 and is_video(media[0])):
            raise ValueError("FB Reels 只能发一个竖屏视频")

    status = "draft" if action == "draft" else "scheduled"
    if action == "now":
        when = db.now_utc()
    if post_id is None:
        db.create_post(client_id, text, media, platforms, when, status)
    else:
        db.update_post(post_id, client_id=client_id, text=text, media=media,
                       platforms=platforms, scheduled_at=when, status=status)
    if action == "now":
        kick()
        return "posting"
    return status


SAVED = {"draft": "已存草稿", "scheduled": "已排期", "posting": "发布中"}


@app.post("/posts")
async def create_post(client_id: int = Form(...), text: str = Form(""), platforms: list[str] = Form([]),
                      scheduled_at: str = Form(""), action: str = Form("draft"),
                      files: list[UploadFile] = File([])):
    try:
        status = await _save_post(None, client_id, text, platforms, scheduled_at, action, files, [])
    except ValueError as e:
        return redirect(f"/posts/new?client_id={client_id}", err=str(e))
    return redirect("/", msg=SAVED[status])


@app.post("/posts/{post_id}")
async def update_post(post_id: int, client_id: int = Form(...), text: str = Form(""),
                      platforms: list[str] = Form([]), scheduled_at: str = Form(""),
                      action: str = Form("draft"), keep_media: list[str] = Form([]),
                      files: list[UploadFile] = File([])):
    post = db.get_post(post_id)
    if not post:
        raise HTTPException(404)
    if post["status"] in ("posting", "done", "rendering"):
        return redirect(f"/posts/{post_id}", err="这条帖子现在不能修改")
    keep = [m for m in keep_media if m in post["media"]]
    try:
        status = await _save_post(post_id, client_id, text, platforms, scheduled_at, action, files, keep)
    except ValueError as e:
        return redirect(f"/posts/{post_id}", err=str(e))
    return redirect("/", msg=SAVED[status])


@app.post("/posts/{post_id}/retry")
def retry_post(post_id: int):
    post = db.get_post(post_id)
    if not post or post["status"] not in ("failed", "partial"):
        return redirect(f"/posts/{post_id}", err="只有失败的帖子可以重试")
    if any(r["platform"] == "render" for r in db.results_for(post_id)):
        return redirect(f"/posts/{post_id}", err="剪辑失败的帖子请重新生成视频")
    db.update_post(post_id, status="scheduled", scheduled_at=db.now_utc())
    kick()
    return redirect("/", msg="重试中")


@app.post("/posts/{post_id}/delete")
def remove_post(post_id: int):
    post = db.get_post(post_id)
    if post and post["status"] == "posting":
        return redirect(f"/posts/{post_id}", err="正在发布，稍后再删")
    db.delete_post(post_id)
    return redirect("/", msg="已删除")


# ---------------------------------------------------------------- 素材库 + 自动剪辑
@app.get("/assets", response_class=HTMLResponse)
def assets_page(request: Request, client_id: int | None = None):
    clients = db.list_clients()
    if not clients:
        return redirect("/clients", err="先添加一个店铺")
    client_id = client_id if any(c["id"] == client_id for c in clients) else clients[0]["id"]
    return render(request, "assets.html", clients=clients, client_id=client_id, assets=db.list_assets(client_id),
                  music=studio.list_music(), ffmpeg_ok=media.available(), fonts_ok=media.fonts_ready(),
                  shaping_ok=media.shaping_ok())


@app.post("/assets/upload")
async def assets_upload(client_id: int = Form(...), files: list[UploadFile] = File([])):
    back = f"/assets?client_id={client_id}"
    if not db.get_client(client_id):
        raise HTTPException(404)
    try:
        names = await save_uploads(files)
    except ValueError as e:
        return redirect(back, err=str(e))
    errors = []
    for name in names:
        try:
            studio.add_asset(client_id, name)
        except ValueError as e:
            errors.append(str(e))
    ok = len(names) - len(errors)
    if errors:
        return redirect(back, err=f"已上传 {ok} 个；" + "；".join(errors)[:300])
    return redirect(back, msg=f"已上传 {ok} 个" if ok else "")


@app.post("/assets/{asset_id}/delete")
def assets_delete(asset_id: int, client_id: int = Form(...)):
    studio.delete_asset(asset_id)
    return redirect(f"/assets?client_id={client_id}", msg="已删除")


@app.post("/assets/video")
def assets_video(client_id: int = Form(...), asset_ids: list[int] = Form([]), topic: str = Form("")):
    try:
        studio.create_video(client_id, asset_ids or None, topic.strip())
    except ValueError as e:
        return redirect(f"/assets?client_id={client_id}", err=str(e))
    return redirect(f"/?client_id={client_id}", msg="剪辑中")


@app.post("/music/upload")
async def music_upload(client_id: int = Form(0), files: list[UploadFile] = File([])):
    back = f"/assets?client_id={client_id}" if client_id else "/assets"
    count = 0
    for f in files or []:
        if not f or not f.filename:
            continue
        ext = Path(f.filename).suffix.lower()
        if ext not in studio.MUSIC_EXT:
            return redirect(back, err=f"不支持的音乐格式：{f.filename}")
        safe = "".join(ch for ch in Path(f.filename).stem if ch.isalnum() or ch in " -_")[:60].strip() or "track"
        dest = studio.music_dir() / f"{safe}-{uuid.uuid4().hex[:6]}{ext}"
        with dest.open("wb") as out:
            while chunk := await f.read(1024 * 1024):
                out.write(chunk)
        count += 1
    return redirect(back, msg=f"已上传 {count} 首" if count else "")


@app.post("/music/delete")
def music_delete(name: str = Form(...), client_id: int = Form(0)):
    if name in studio.list_music():  # 只删列表里有的，防止路径穿越
        (studio.music_dir() / name).unlink(missing_ok=True)
    return redirect(f"/assets?client_id={client_id}" if client_id else "/assets", msg="已删除")


# ---------------------------------------------------------------- 内容工坊
PACK_LABEL = {"working": "生成中", "done": "完成", "failed": "失败"}
templates.env.globals.update(PACK_LABEL=PACK_LABEL)


@app.get("/workshop", response_class=HTMLResponse)
def workshop_page(request: Request, client_id: int | None = None):
    clients = db.list_clients()
    if not clients:
        return redirect("/clients", err="先添加一个店铺")
    client_id = client_id if any(c["id"] == client_id for c in clients) else clients[0]["id"]
    packs = db.list_packs(client_id)
    thumbs = {a["id"]: a for a in db.get_assets(sorted({i for p in packs for i in p["asset_ids"][:4]}))}
    return render(request, "workshop.html", clients=clients, client_id=client_id, packs=packs, thumbs=thumbs)


@app.post("/workshop")
async def workshop_create(client_id: int = Form(...), note: str = Form(""), asset_ids: list[int] = Form([]),
                          files: list[UploadFile] = File([])):
    if not db.get_client(client_id):
        raise HTTPException(404)
    back = f"/workshop?client_id={client_id}"
    if not ai.enabled():
        return redirect(back, err="还没配置 AI：请在 .env 里填 AI_BASE_URL、AI_API_KEY、AI_MODEL")
    try:
        names = await save_uploads(files)
    except ValueError as e:
        return redirect(back, err=str(e))
    ids, errors = list(asset_ids), []
    for name in names:  # 上传的素材也进素材库，以后剪视频能用
        try:
            ids.append(studio.add_asset(client_id, name))
        except ValueError as e:
            errors.append(str(e))
    if errors and not ids:
        return redirect(back, err="；".join(errors)[:300])
    try:
        pack_id = workshop.create(client_id, ids, note)
    except ValueError as e:
        return redirect(back, err=str(e))
    return redirect(f"/workshop/{pack_id}", err="；".join(errors)[:300])


@app.get("/workshop/{pack_id}", response_class=HTMLResponse)
def pack_page(request: Request, pack_id: int):
    pack = db.get_pack(pack_id)
    if not pack:
        raise HTTPException(404)
    return render(request, "pack.html", pack=pack, client=db.get_client(pack["client_id"]),
                  assets=db.get_assets(pack["asset_ids"]))


@app.post("/workshop/{pack_id}/redo")
def pack_redo(pack_id: int, feedback: str = Form(""), remember: str = Form("")):
    if not db.get_pack(pack_id):
        raise HTTPException(404)
    if not workshop.redo(pack_id, feedback, bool(remember)):
        return redirect(f"/workshop/{pack_id}", err="正在生成，稍等")
    return redirect(f"/workshop/{pack_id}", msg="已记住这条要求" if feedback.strip() and remember else "")


@app.post("/workshop/{pack_id}/draft")
def pack_draft(pack_id: int, platform: str = Form(...), text: str = Form(...)):
    pack = db.get_pack(pack_id)
    if not pack or platform not in ("facebook", "tiktok"):
        raise HTTPException(404)
    files = workshop.post_media(db.get_assets(pack["asset_ids"]), platform)
    if platform == "tiktok" and not files:
        return redirect(f"/workshop/{pack_id}", err="TikTok 要有视频或照片")
    post_id = db.create_post(pack["client_id"], text.strip(), files, [platform], None, "draft",
                             source="workshop")
    return redirect(f"/posts/{post_id}", msg="已存成草稿")


@app.post("/workshop/{pack_id}/delete")
def pack_delete(pack_id: int):
    pack = db.get_pack(pack_id)
    if pack:
        db.delete_pack(pack_id)
    return redirect(f"/workshop?client_id={pack['client_id']}" if pack else "/workshop", msg="已删除")


# ---------------------------------------------------------------- AI 生成
@app.get("/ai", response_class=HTMLResponse)
def ai_page(request: Request, client_id: int | None = None):
    clients = db.list_clients()
    if not clients:
        return redirect("/clients", err="先添加一个店铺")
    return render(request, "ai.html", clients=clients, client_id=client_id or clients[0]["id"])


@app.post("/ai")
def ai_generate(client_id: int = Form(...), topic: str = Form(""), count: int = Form(7),
                platforms: list[str] = Form(["facebook"])):
    client = db.get_client(client_id)
    try:
        texts = ai.generate(client, topic, count)
    except ai.AIError as e:
        return redirect(f"/ai?client_id={client_id}", err=str(e))
    platforms = [p for p in platforms if p in publisher.PLATFORMS]
    for t in texts:
        db.create_post(client_id, t, [], platforms, None, "draft")
    return redirect(f"/?client_id={client_id}", msg=f"已生成 {len(texts)} 条草稿")


# ---------------------------------------------------------------- 店铺
@app.get("/clients", response_class=HTMLResponse)
def clients_page(request: Request):
    return render(request, "clients.html", clients=db.list_clients())


@app.post("/clients")
def create_client(name: str = Form(...), description: str = Form(""), languages: str = Form("中文, ລາວ"),
                  tone: str = Form(""), fb_page_id: str = Form(""), fb_page_token: str = Form("")):
    data = {"name": name.strip(), "description": description, "languages": languages,
            "tone": tone, "fb_page_id": fb_page_id.strip()}
    if fb_page_token.strip():
        data["fb_page_token"] = fb_page_token.strip()
    cid = db.save_client(data)
    return redirect(f"/clients/{cid}", msg="已添加")


@app.get("/clients/{client_id}", response_class=HTMLResponse)
def client_page(request: Request, client_id: int):
    client = db.get_client(client_id)
    if not client:
        raise HTTPException(404)
    return render(request, "client.html", client=client)


@app.post("/clients/{client_id}")
def update_client(client_id: int, name: str = Form(...), description: str = Form(""),
                  languages: str = Form(""), tone: str = Form(""), fb_page_id: str = Form(""),
                  fb_page_token: str = Form(""), auto_reply: str = Form(""),
                  reply_instructions: str = Form(""), away_message: str = Form(""),
                  comment_reply: str = Form(""), comment_public: str = Form(""), comment_dm: str = Form(""),
                  autopilot_on: str = Form("", alias="autopilot"), auto_times: str = Form("11:45, 19:30"),
                  auto_topics: str = Form(""), tt_mode: str = Form("auto"), style_notes: str = Form("")):
    data = {"name": name.strip(), "description": description, "languages": languages, "tone": tone,
            "fb_page_id": fb_page_id.strip(), "auto_reply": 1 if auto_reply else 0,
            "reply_instructions": reply_instructions, "away_message": away_message,
            "comment_reply": 1 if comment_reply else 0, "comment_public": comment_public,
            "comment_dm": comment_dm, "autopilot": 1 if autopilot_on else 0, "auto_times": auto_times.strip(),
            "auto_topics": auto_topics.strip(), "style_notes": style_notes.strip(), "tt_mode": tt_mode if tt_mode in ("auto", "direct", "inbox") else "auto"}
    try:
        autopilot.parse_times(auto_times)
    except ValueError as e:
        return redirect(f"/clients/{client_id}", err=str(e))
    if fb_page_token.strip():  # 留空 = 不修改
        data["fb_page_token"] = fb_page_token.strip()
    db.save_client(data, client_id)

    # 保存即检查：有主页就测试连接，开了自动回复就订阅消息（开了评论回复再订阅 feed），再安排自动运营
    c = db.get_client(client_id)
    fb = connections.check_facebook(c)
    c = db.get_client(client_id)
    err = ""
    if fb == "error":
        err = f"Facebook 连接失败：{c['fb_error']}"
    elif fb == "ok" and (c["auto_reply"] or c["comment_reply"]) and messenger_ready():
        try:
            facebook.subscribe_page(c["fb_page_id"], c["fb_page_token"], comments=bool(c["comment_reply"]))
        except Exception as e:  # noqa: BLE001
            err = f"订阅消息失败：{e}"
    planned = autopilot.plan(db.get_client(client_id))
    if err:
        return redirect(f"/clients/{client_id}", err=f"已保存，但{err}")
    msg = "已保存" + (f" · {c['fb_page_name']}" if fb == "ok" else "") + (f" · 新安排 {planned} 条" if planned else "")
    return redirect(f"/clients/{client_id}", msg=msg)


@app.post("/clients/{client_id}/check")
def check_client(client_id: int):
    connections.check(client_id)
    c = db.get_client(client_id)
    bad = [x for x, st in (("Facebook", c["fb_status"]), ("TikTok", c["tt_status"])) if st == "error"]
    if bad:
        return redirect(f"/clients/{client_id}", err="、".join(bad) + " 连接失败")
    return redirect(f"/clients/{client_id}", msg="已检查")


@app.post("/clients/{client_id}/delete")
def remove_client(client_id: int):
    db.delete_client(client_id)
    return redirect("/clients", msg="已删除")


@app.get("/clients/{client_id}/tiktok/connect")
def tiktok_connect(client_id: int):
    state = secrets.token_urlsafe(24)
    db.save_state(state, client_id)
    try:
        return RedirectResponse(tiktok.auth_url(state), status_code=303)
    except tiktok.TikTokError as e:
        return redirect(f"/clients/{client_id}", err=str(e))


@app.get("/tiktok/callback")
def tiktok_callback(state: str = "", code: str = "", error: str = "", error_description: str = ""):
    client_id = db.pop_state(state) if state else None
    if not client_id:
        return redirect("/clients", err="授权已过期，请重新连接 TikTok")
    if error or not code:
        return redirect(f"/clients/{client_id}", err=f"TikTok 授权取消：{error_description or error}")
    try:
        fields = tiktok.exchange_code(code)
        try:
            fields["tt_username"] = tiktok.creator_info(fields["tt_access_token"]).get("creator_username", "")
        except tiktok.TikTokError:
            pass
        db.save_client(fields, client_id)
    except Exception as e:  # noqa: BLE001
        return redirect(f"/clients/{client_id}", err=f"TikTok 连接失败：{e}")
    if connections.check_tiktok(db.get_client(client_id)) == "limited":
        return redirect(f"/clients/{client_id}", msg="TikTok 已连接 · 应用未过审核，发出的内容仅自己可见")
    return redirect(f"/clients/{client_id}", msg="TikTok 已连接")


@app.post("/clients/{client_id}/tiktok/disconnect")
def tiktok_disconnect(client_id: int):
    db.save_client({"tt_open_id": "", "tt_access_token": "", "tt_refresh_token": "",
                    "tt_expires_at": "", "tt_username": "", "tt_status": "", "tt_error": ""}, client_id)
    return redirect(f"/clients/{client_id}", msg="TikTok 已断开")


# ---------------------------------------------------------------- Messenger webhook（公开）
@app.get("/webhooks/facebook")
def fb_webhook_verify(request: Request):
    q = request.query_params
    if (q.get("hub.mode") == "subscribe" and config.FB_VERIFY_TOKEN
            and secrets.compare_digest(q.get("hub.verify_token", ""), config.FB_VERIFY_TOKEN)):
        return PlainTextResponse(q.get("hub.challenge", ""))
    raise HTTPException(403, "verify token mismatch")


@app.post("/webhooks/facebook")
async def fb_webhook(request: Request, background: BackgroundTasks):
    body = await request.body()
    if not messenger.verify_signature(body, request.headers.get("X-Hub-Signature-256", "")):
        raise HTTPException(403, "bad signature")
    try:
        payload = json.loads(body)
    except ValueError:
        raise HTTPException(400, "bad json")
    background.add_task(messenger.handle_payload, payload)  # 先回 200，AI 在后台生成
    return PlainTextResponse("EVENT_RECEIVED")


# ---------------------------------------------------------------- 评论
@app.get("/comments", response_class=HTMLResponse)
def comments_page(request: Request, client_id: int | None = None):
    return render(request, "comments.html", items=db.list_comments(client_id=client_id),
                  clients=db.list_clients(), client_id=client_id)


# ---------------------------------------------------------------- 收件箱
@app.get("/inbox", response_class=HTMLResponse)
def inbox(request: Request, client_id: int | None = None):
    return render(request, "inbox.html", convs=db.list_conversations(client_id=client_id), conv=None)


@app.get("/inbox/{conv_id}", response_class=HTMLResponse)
def conversation(request: Request, conv_id: int):
    conv = db.get_conversation(conv_id)
    if not conv:
        raise HTTPException(404)
    db.update_conversation(conv_id, unread=0)
    conv["unread"] = 0
    return render(request, "inbox.html", convs=db.list_conversations(), conv=conv,
                  client=db.get_client(conv["client_id"]), msgs=db.messages_for(conv_id))


@app.post("/inbox/{conv_id}/reply")
def conversation_reply(conv_id: int, text: str = Form(...)):
    if not text.strip():
        return redirect(f"/inbox/{conv_id}")
    try:
        messenger.manual_reply(conv_id, text.strip())
    except Exception as e:  # noqa: BLE001
        return redirect(f"/inbox/{conv_id}", err=f"发送失败：{e}")
    return redirect(f"/inbox/{conv_id}", msg="已发送")


@app.post("/inbox/{conv_id}/pause")
def conversation_pause(conv_id: int):
    messenger.pause(conv_id, hours=24 * 365)
    return redirect(f"/inbox/{conv_id}", msg="AI 已暂停")


@app.post("/inbox/{conv_id}/resume")
def conversation_resume(conv_id: int):
    messenger.resume(conv_id)
    return redirect(f"/inbox/{conv_id}", msg="AI 已恢复")
