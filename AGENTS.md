# AutoPost — 给 AI 编程助手的说明

FastAPI + Jinja + SQLite，一个进程，没有前端构建步骤。

## 命令
- 测试：`pytest -q`（所有外部接口都用 `httpx.MockTransport` 模拟，不需要网络；剪辑测试要 ffmpeg 和字体，见 CI）
- 本地运行：`ADMIN_PASSWORD=dev AUTOPOST_NO_SCHEDULER=1 uvicorn app.main:app --reload`
- 部署：推到 `main`，服务器上的 `deploy/update.sh` 自动更新（systemd 或 Docker）

## 结构
| 文件 | 职责 |
|---|---|
| `app/main.py` | 所有路由。页面：`/` `/posts/{id}` `/workshop` `/workshop/{id}` `/assets` `/inbox` `/inbox/{id}` `/comments` `/clients` `/clients/{id}` `/ai` |
| `app/publisher.py` | 定时任务：取到点的帖子 → 逐平台发布 → 记录结果 |
| `app/messenger.py` | Messenger webhook 事件 → AI 回复 / 人工接管 / 转人工；`feed` 变更转给 `comments.py` |
| `app/comments.py` | 评论 → 公开回复 + 私信（Private Reply），私信记进收件箱 |
| `app/studio.py` | 素材库 + 自动剪辑流程：挑素材 → AI 写字 → 后台剪辑 → 草稿（失败记在 results，platform = `render`） |
| `app/workshop.py` | 内容工坊：素材 + 说明 → AI 看图（图片、视频截帧）→ FB 3 个版本 + TikTok 方案（`packs` 表，后台线程，working → done / failed）；“记住”的意见存进店铺 `style_notes` |
| `app/media.py` | ffmpeg 剪竖屏视频、Pillow 画字幕；只处理文件，不碰数据库 |
| `app/autopilot.py` | 自动运营：每小时给开了的店补齐未来 36 小时的发布时段（`auto_slots`），调 `studio.create_video(schedule_at=…)` |
| `app/connections.py` | 检查各店 Facebook / TikTok 连接状态（保存时、手动、每 6 小时、发布结果），存在 `fb_status` / `tt_status` |
| `app/facebook.py` `app/tiktok.py` `app/ai.py` | 外部接口，只做 HTTP，不碰数据库 |
| `app/db.py` | 唯一碰 SQLite 的地方；新字段写进 `CLIENT_MIGRATIONS` |
| `app/http.py` | 所有 HTTP 都走 `http.client()`，测试替换 `http.TRANSPORT` |
| `app/templates/` `app/static/style.css` | 页面和唯一的样式表 |

## 不能破坏的约定
- **不重复发布**：`db.claim_post` 原子地把 `scheduled` 改成 `posting`；重试只发没有成功记录的平台（`db.succeeded_platforms`）。
- **不重复回复**：消息按 Meta 的 `mid` 去重；回声消息的 `mid` 已存在 = 本系统发的，否则 = 真人回复 → 暂停 AI。
- **评论不自己回自己**：按 `comment_id` 去重；`from.id` 是主页或 `comment_id` 是本系统发的回复（`reply_id`）就忽略；每人每帖最多私信一次。
- `/webhooks/*` 和 `/static/*` 不需要登录，其余都要；webhook 必须校验 `X-Hub-Signature-256`。
- 数据库里时间一律 UTC `YYYY-MM-DDTHH:MM:SSZ`；只在页面上按 `TIMEZONE` 显示。
- AI 只能用店铺资料里的事实；回复必须是 `{"reply": ..., "handoff": ...}`；评论回复是 `{"reply", "dm", "handoff"}`，格式不对就不发。
- **自动运营不重复、不复活**：`db.claim_slot` 原子占时段；占过的时段帖子被删也不再安排。
- TikTok 发布方式 `publisher.tiktok_mode`：auto = 仅自己可见时送草稿箱（inbox），否则直接发。
- 内容工坊的 AI 输出经 `ai._clean_pack` 整理成固定结构，没有 FB 文案或 TikTok caption 就算失败；模型拒收图片（400/404/415/422）时退回纯文字再试一次，记 `vision=0`。
- 字幕必须能排 ລາວ/ไทย：按文字切换字体（`media._runs`），断行不拆开元音和声调符号。

## 界面原则
- 不写标语、提示文字和次要标签；页面看不懂就改布局，不加说明。
- 一个页面只有一个主按钮（黑色 `.primary`）。
- 状态用 `.status .s-<状态>`（圆点 + 一个词）。
- 新样式写进 `style.css` 现有的分区，用 `:root` 里的变量，不写行内颜色。
- 表单字段要有 `name`，没有可见标签的控件要有 `aria-label`，方便人和浏览器智能体操作。

## 改完之后
跑 `pytest -q`；改了页面就在 `tests/test_app.py` 的页面列表里确认它能打开。
