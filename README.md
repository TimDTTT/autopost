# AutoPost

多家店的 Facebook 和 TikTok：定时发帖、AI 生成草稿、Messenger AI 自动回复。

- **帖子**：文字、多图或视频，定时发到 Facebook / TikTok；失败可重试，成功的平台不会重发
- **收件箱**：客户消息由 AI 用客户的语言回复；店主亲自回复后 AI 让开；答不了的转“待人工”
- **评论**：帖子下的评论自动公开回复，问价格的自动私信；客户回私信后由收件箱的 AI 接着聊
- **文案（内容工坊）**：传照片、截图、视频，写一句说明，AI 看懂素材后分别写 Facebook 帖子（3 个角度）和 TikTok 方案（开头、画面字、脚本、文案）
- **素材 + 自动剪辑**：每家店一个素材库，一键剪成带字幕和音乐的竖屏短视频，发 FB Reels 和 TikTok
- **自动运营**：每天按设定的时间自动剪视频、写文案、排期发布，内容方向轮换
- **店铺**：每家店一个主页、一个 TikTok 账号、一份资料（AI 只用这份资料）
- 数据都在 `data/`（SQLite + 上传的图片视频），后台有密码

---

## 一、部署到服务器（Ubuntu 22.04，以首尔服务器为例）

### 1. 装 Docker（装过就跳过）
```bash
curl -fsSL https://get.docker.com | sudo sh
```

### 2. 上传代码并配置
```bash
# 把整个 autopost 文件夹传到服务器，例如 /opt/autopost
cd /opt/autopost
cp .env.example .env
nano .env        # 至少改 ADMIN_PASSWORD 和 PUBLIC_BASE_URL
```

### 3. 启动
```bash
docker compose up -d --build
docker compose logs -f      # 看日志，Ctrl+C 退出
```
现在服务在服务器本机的 `127.0.0.1:8000`。

### 4. 配域名和 https（TikTok 必须用 https）
1. 在 DNS 里加一条 A 记录：`post.548980.online` → 服务器 IP（子域名随你取）
2. 装 nginx 和证书：
```bash
sudo apt install -y nginx certbot python3-certbot-nginx
sudo cp deploy/nginx-autopost.conf /etc/nginx/sites-available/autopost
sudo nano /etc/nginx/sites-available/autopost      # 改成你的域名
sudo ln -s /etc/nginx/sites-available/autopost /etc/nginx/sites-enabled/
sudo nginx -t && sudo systemctl reload nginx
sudo certbot --nginx -d post.548980.online
```
3. 腾讯云安全组放行 80 和 443 端口。
4. 浏览器打开 `https://post.548980.online`，用 `.env` 里的账号密码登录。

### 5. 自动更新（推荐，只需设置一次）
服务器每 5 分钟检查一次 GitHub：`main` 有新提交、而且 GitHub 上的测试通过了，就自动更新并重启；新版本启动失败会自动退回旧版本。`.env` 和 `data/` 不会被动到。

`deploy/update.sh` 自动识别两种运行方式：
- **systemd**：有名为 `autopost` 的服务就用它。Python 环境和端口从服务的启动命令（`ExecStart`）里读，`requirements.txt` 变了会自动装依赖，然后 `systemctl restart autopost`
- **Docker**：没有这个服务、但装了 docker，就用 `docker compose up -d --build`

服务名不是 `autopost`，或者端口读不出来时，在 crontab 那一行前面加上 `AUTOPOST_SERVICE=名字` 或 `AUTOPOST_PORT=端口`。

```bash
sudo apt install -y git
cd /opt/autopost
O=$(stat -c %U .)          # 代码目录的主人（一般是 autopost），git 用这个用户跑，文件归属不变
# 把这个文件夹变成 GitHub 仓库的副本（.env、.venv 和 data/ 保留；服务器上改过的代码会被覆盖）
sudo -H -u "$O" git init -q
sudo -H -u "$O" git remote add origin https://github.com/TimDTTT/autopost.git
sudo -H -u "$O" git fetch -q origin main
sudo -H -u "$O" git checkout -q -f -B main origin/main
# 第一次要手动重启，换上新代码，并确认能打开（端口换成你的）
sudo systemctl restart autopost
sleep 5 && curl -fsS -o /dev/null http://127.0.0.1:3900/static/style.css && echo 正常
# 每 5 分钟检查一次（cron 用 root 跑；脚本里 git/pip 会自动换成目录主人）
(sudo crontab -l 2>/dev/null; echo '*/5 * * * * /opt/autopost/deploy/update.sh >> /var/log/autopost-update.log 2>&1') | sudo crontab -
```
看更新记录：`tail /var/log/autopost-update.log`。想马上更新不等 5 分钟：`sudo /opt/autopost/deploy/update.sh`。
想暂停自动更新：`sudo crontab -e`，删掉那一行。

没设置自动更新时，手动更新：`git pull`，再 `sudo systemctl restart autopost`（Docker 方式用 `docker compose up -d --build`）。
备份：定期把 `data/` 文件夹打包下载。

---

## 二、连接 Facebook 主页

系统用的是**主页的 Page Access Token**。按下面做一次，拿到的主页 token 一般不会过期（除非改密码或撤销授权）。

1. 打开 https://developers.facebook.com → 我的应用 → 创建应用（类型选“企业/Business”）。
2. 打开 **Graph API Explorer**（工具 → Graph API Explorer），右上角选你的应用。
3. 加权限：`pages_show_list`、`pages_read_engagement`、`pages_manage_posts`，点 **Generate Access Token**，登录并勾选要管理的主页。
4. 把这个短期 token 变成长期：打开 **Access Token Debugger**，粘贴 token → 点 **Extend Access Token**，复制新的长期 token。
5. 回到 Graph API Explorer，用长期 token 请求 `me/accounts`，返回结果里每个主页都有 `id` 和 `access_token`。
6. 在后台 **店铺** 里填：主页 ID = `id`，主页 Token = 那个主页的 `access_token`，点 **保存**。保存时会自动测试连接，成功会显示主页名称。

**给客户的店铺发帖：** 让店主在主页设置里把你的 Facebook 账号加为主页管理员（或有“发帖”权限的角色），然后你按上面第 3–6 步拿到他主页的 token。
应用在“开发模式”下，只要你本人既是应用管理员、又在主页上有角色，就可以发帖。如果以后要让别人自己授权，需要提交 Meta 应用审核。

---

## 三、连接 TikTok 账号

1. 打开 https://developers.tiktok.com → Manage apps → 创建应用。
2. 添加产品 **Login Kit** 和 **Content Posting API**（打开 Direct Post）。
3. 在 Login Kit 里把 Redirect URI 设为：`https://post.548980.online/tiktok/callback`（换成你的域名）。
4. 权限（scopes）勾选 `user.info.basic`、`video.publish` 和 `video.upload`（Content Posting API 里 Direct Post 和 Upload 都打开）。
5. 把 Client key 和 Client secret 填进 `.env` 的 `TIKTOK_CLIENT_KEY`、`TIKTOK_CLIENT_SECRET`，然后 `docker compose up -d` 重启。
6. 后台 → 店铺 → **连接 TikTok**，用这家店的 TikTok 账号登录授权。token 会自动续期。

**重要限制：**
- **应用没通过 TikTok 审核之前，直接发布的内容只能是“仅自己可见”**（店铺页 TikTok 显示 🟠 仅自己可见）。所以店铺设置里 **TikTok 发布方式** 默认是“自动”：
  - 仅自己可见时 → **送到草稿箱**：视频出现在 TikTok App 的收件箱/草稿里，你在 App 里点发布，可以公开。**视频文案 TikTok 不会带过去**，在 AutoPost 的帖子页复制文案，发布时粘贴（也可以顺便加热门音乐）
  - 审核通过后 → 直接发布，全自动
  - 也可以固定选“直接发布”或“草稿箱”
  - 要公开直接发布，需要在开发者后台提交 Content Posting API 审核
- TikTok 只能发**视频或图片**，不能只发文字。
- **图片帖**是让 TikTok 从你的服务器拉图片，所以要在 TikTok 开发者后台验证域名（URL prefix 填 `https://post.548980.online/media/`）。视频帖是直接上传，不需要验证域名。

---

## 四、Messenger 自动回复

### 1. Meta 应用后台设置（只做一次）
1. 在第二节创建的应用里，添加产品 **Messenger**。
2. **应用设置 → 基本**：复制 App ID 和 App Secret，填进 `.env` 的 `FB_APP_ID`、`FB_APP_SECRET`；再自己定一串 `FB_VERIFY_TOKEN`。然后 `docker compose up -d` 重启。
3. **Messenger → 设置 → Webhooks**：
   - 回调网址：`https://post.548980.online/webhooks/facebook`
   - 验证口令：和 `.env` 里的 `FB_VERIFY_TOKEN` 一样
   - 订阅字段勾选：`messages`、`messaging_postbacks`、`message_echoes`
   - 要用评论自动回复：再到 **Webhooks → 主页（Page）** 订阅 `feed`
4. 重新生成主页 token（第二节第 3 步），权限要**额外加上** `pages_messaging` 和 `pages_manage_metadata`（用评论自动回复还要加 `pages_manage_engagement`），把新 token 填进店铺设置。

### 2. 每家店
1. 后台 → 店铺 → 打开 **AI 自动回复**，写好“回复规则”（例如“预订请让客户留日期和电话”“押金 200 万基普”），点 **保存**。保存时会自动订阅这个主页的消息。
2. 用另一个 Facebook 账号给主页发条消息测试，后台 **收件箱** 里能看到对话和 AI 的回复。

### 3. 工作方式
- AI 只根据店铺的“介绍”和“回复规则”回答，不会编价格。遇到资料里没有的问题、下单/预订、投诉、要找真人时，会回一句“工作人员会尽快联系您”，然后把对话标成 **待人工**，AI 停止回复这个客户。
- 店主在 Facebook / Meta Business Suite 里亲自回复了，系统会发现，AI 在这个对话暂停 `HUMAN_PAUSE_HOURS` 小时（默认 12）。
- 处理完后在对话里点 **恢复 AI**。也可以随时点“暂停 AI”。
- 没配置 AI 或 AI 出错时，发“备用回复”那句话（同一个客户 12 小时内只发一次）。
- Meta 规定：客户最后一条消息 24 小时后，主页就不能再主动回复了。

### 4. 评论自动回复
1. 后台 → 店铺 → 打开 **AI 回复评论**（没配置 AI 时叫“自动回复评论”），点 **保存**。保存时会给这个主页订阅 `feed`。
2. 用另一个账号在主页的帖子下留言测试，后台 **评论** 里能看到每条评论、公开回复了什么、私信了什么。

工作方式：
- **有 AI**：AI 只根据店铺“介绍”和“回复规则”回答。问价格、详情、怎么预订的，公开回一句“已私信您”，再把详情私信给他；点赞、表情、“谢谢”、广告不回；投诉只礼貌回一句，标成 **待人工**。AI 能看到评论所在的帖子（限本系统发的帖子）。
- **没有 AI**：用店铺里填的“公开回复”和“私信”固定话术，只回复顶层评论（不回楼中楼），同一个人在同一条帖子下只回一次。
- 同一个人在同一条帖子下**只私信一次**；Facebook 也规定每条评论只能私信一次，且要在评论后 7 天内。
- 私信会出现在 **收件箱**，客户回复后由 Messenger 自动回复接着聊。
- 主页自己的评论和本系统发出的回复会被忽略，不会自己回自己。

### 5. ⚠️ 重要限制：Meta 审核
应用在 **开发模式** 下，只有在应用里有角色的人（管理员、开发者、测试员）发的消息才会推送过来，所以你自己测试没问题，**真实客户的消息收不到**。
要给真实客户用，需要把应用切到 **上线（Live）**，并通过 Meta 应用审核拿到 `pages_messaging` 的高级权限（通常还要做商家验证）。评论自动回复同样如此，还要申请 `pages_manage_engagement` 和 `pages_read_engagement` 的高级权限。审核时要录屏演示功能，提交前先在开发模式里把流程测通。

---

## 五、素材库和自动剪辑

### 1. 服务器装一次（剪辑和字幕要用）
```bash
sudo apt install -y ffmpeg fonts-noto-cjk fonts-noto-core libraqm0
sudo systemctl restart autopost
```
`ffmpeg` 剪辑视频；字体负责中文、ລາວ、ไทย；`libraqm0` 让 ລາວ/ไทย 的元音和声调正确叠在字母上。缺哪样，**素材** 页右上角会显示出来。

### 2. 使用
1. **素材** → 选店铺 → 上传这家店的照片和视频（手机拍的就行，越多越好，竖着拍最好）。
2. 点 **生成视频**：没选素材就自动挑用得最少的几个；也可以先点选想用的素材。大约 1 分钟后，帖子列表里多一条草稿：
   - 竖屏 1080×1920、15 秒左右：照片慢慢平移，视频截取精彩的几秒，横拍的素材放中间、背景模糊
   - 配了 AI 时，AI 写视频上的大字（每种语言一行）和发布文案
   - 音乐：从 **素材** 页下面的音乐里随机选一首；没有音乐就是静音
3. 打开草稿检查，点“定时发布”或“立即发布”。默认发 **FB Reels** 和 **TikTok**。

**音乐要用可以商用的**，例如 Pixabay Music、YouTube 音频库里标明可商用的曲子。不要用流行歌，平台会静音或下架。
TikTok 上想用热门音乐，可以在 App 里发布前自己换。

### 3. FB Reels
帖子平台选 **FB Reels**：只能发一个竖屏视频（3 到 90 秒）。Reels 的自然流量通常比普通帖子大很多。权限和普通发帖一样，不用额外申请。

---

### 4. 自动运营
店铺 → **自动运营** 打开，填 **每天发布时间**（万象时间，逗号分开，例如 `11:45, 19:30`，每天最多 6 条），点保存。

- 系统每小时看一次未来 36 小时：哪个时间还没安排，就从素材库挑素材剪一条视频、AI 写文案，剪好直接排期
- 发到已连接的平台：Facebook 连好 → FB Reels；TikTok 连好 → TikTok（按“TikTok 发布方式”）
- **内容方向** 一行一个，按顺序轮换，AI 按这个方向写文案。默认 5 个方向，可以改成你自己的（例如“周末自驾路线推荐”）
- 帖子列表里自动生成的帖子标着“自动”。不想要哪条，直接删掉，那个时间不会再补
- 没在工作时，店铺页“自动运营”旁边会写原因：素材不够（至少 3 个）、没有正常连接的账号、服务器没装 ffmpeg……
- 素材越多，视频越不重复（系统优先用用得少的素材）。建议每家店至少 20 个，并且经常补充新的

---

## 六、配置 AI 生成（可选）

`.env` 里填任何 OpenAI 兼容接口的 `AI_BASE_URL`、`AI_API_KEY`、`AI_MODEL`（例子见 `.env.example`），重启即可。

用法：帖子 → **AI 生成** → 选店铺、写主题（如“下周介绍新到的 SUV，周末优惠”）、条数 → 生成。（配置好 AI 后才会出现这个按钮）
生成的帖子都是**草稿**。AI 只会用店铺“介绍”里写的信息，缺的真实信息会标成【待补充：xxx】。逐条打开检查、加图、选时间，再点“定时发布”。

### 文案（内容工坊）

左侧 **文案** → 选店铺 → 上传照片 / 截图 / 视频（也可以在“素材”里勾选后点 **写文案**）→ 写一句说明（比如“新品芒果冰沙，周末买一送一”）→ **生成**。半分钟左右出结果：

- **AI 看到了什么**：素材内容和卖点；截图里的价格表、菜单文字也会读出来
- **Facebook**：3 个不同角度的版本，可以直接改，**复制** 或 **存为草稿**（带上照片）
- **TikTok**：3 个开头、画面上的字、按镜头写的脚本、音乐风格、发布文案
- **待补充**：缺的真实信息（价格、日期等），文案里用【待补充：xxx】占位
- **重写**：写意见（比如“少用感叹号”“老挝语写得更口语”）再重写；勾 **记住** 会存进店铺的“文案要求”，以后所有文案（包括自动剪辑的）都照着写，可以在店铺页改

要让 AI 看图，`AI_MODEL` 必须支持图片输入（比如 GPT-4o、Claude、Gemini 这类）。不支持时会自动只用文字说明来写，页面上标“模型没看图”。上传的素材同时进素材库。

---

## 七、日常使用

**连接状态**：**店铺** 列表和每家店的页面上，Facebook 和 TikTok 各有一个状态：

| 状态 | 意思 |
|---|---|
| 🟢 已连接 | 能正常发布（Facebook 后面是主页名，TikTok 后面是账号名） |
| 🟠 仅自己可见 | TikTok 已连接，但应用还没通过审核，发出去别人看不到 |
| 🔴 连接失败 | token 失效或权限不够，下面红字是原因；按第二、三节重新连接 |
| ⚪ 未连接 | 还没填主页 / 没连接 TikTok |

保存店铺、连接 TikTok、点 **检查连接** 时会检查，系统每 6 小时也会自动检查一次；发布时遇到 token 失效也会马上变成“连接失败”。


1. **店铺**：输入名称添加，再点进去填介绍、语言（默认“中文, ລາວ”），绑定 Facebook 和 TikTok。
2. **新帖**：选店铺和平台 → 写内容 → 添加图片（最多 10 张）或 1 个视频。
   - 不选时间：按钮是“立即发布”；选了时间：按钮变成“定时发布”；“存草稿”：先不发。
   - 点图片可以移除它。
3. **帖子** 列表右侧是状态：草稿 / 待发布 / 已发布 / 部分失败 / 失败，失败原因直接显示在那一行。点进去可以 **重试**，只会重发失败的平台。

时间都按 `.env` 里的 `TIMEZONE`（默认万象时间）。系统每 60 秒检查一次到点的帖子。

---

## 八、常见问题

| 现象 | 原因 / 解决 |
|---|---|
| Facebook 报 `Invalid OAuth access token` / code 190 | token 失效（改过密码、撤销了授权）。重新按第二节拿主页 token |
| Facebook 报权限错误 (code 200) | token 缺 `pages_manage_posts`，或你不是这个主页的管理员 |
| TikTok 报 `unaudited_client_can_only_post_to_private_accounts` | 应用未审核。账号设成私密可以先测试；要公开发布需要提交审核 |
| TikTok 图片帖失败 | 没设置 `PUBLIC_BASE_URL`，或域名没在 TikTok 后台验证 |
| 上传大视频失败 | 调大 nginx 的 `client_max_body_size` 和 `.env` 的 `MAX_UPLOAD_MB` |
| Meta 后台验证 Webhook 失败 | 域名没 https、`FB_VERIFY_TOKEN` 两边不一致，或改完 .env 没重启 |
| 收不到客户消息 | 打开自动回复后没点保存（保存时才会订阅）；token 缺 `pages_messaging`；应用还在开发模式（只收得到应用成员的消息） |
| 评论没有自动回复 | 店铺没打开评论回复或打开后没保存；Meta 后台主页 Webhook 没订阅 `feed`；token 缺 `pages_manage_engagement`；应用在开发模式（只收得到应用成员的评论） |
| 评论里显示“私信失败” | token 缺 `pages_messaging`；评论超过 7 天；这条评论已经私信过 |
| 素材页显示“没有 ffmpeg / 缺字体 / 缺 libraqm” | 按第五节第 1 步装上，再重启服务 |
| 帖子显示“剪辑：…”失败 | 看错误原因；常见是素材文件损坏或服务器磁盘满了。删掉坏素材，重新点“生成视频” |
| FB Reels 发布失败 | 视频不是竖屏、短于 3 秒或长于 90 秒；用“生成视频”剪出来的都符合要求 |
| 收到消息但 AI 不回 | 店铺没打开“AI 自动回复”；对话处于“待人工/暂停”；AI 没配置且没填备用回复 |
| 帖子状态卡在“失败”，错误写“interrupted” | 发布过程中服务被重启。看平台上是否已经发出，再决定要不要重试 |

---

## 九、开发 / 测试

```bash
pip install -r requirements.txt pytest
pytest -q                       # 用模拟的 Facebook/TikTok/Messenger/AI 接口跑完整流程
ADMIN_PASSWORD=test uvicorn app.main:app --reload
```

代码结构：
```
app/main.py        网页路由 + 定时任务 + Webhook
app/messenger.py   Messenger 自动回复、人工接管、转人工
app/comments.py    评论自动回复 + 私信
app/studio.py      素材库、自动剪辑流程
app/media.py       ffmpeg 剪辑、字幕排版
app/publisher.py   到点发帖、记录结果、重试逻辑
app/facebook.py    Facebook Graph API
app/tiktok.py      TikTok 登录授权 + Content Posting API
app/ai.py          AI 生成文案
app/db.py          SQLite 数据库
app/templates/     页面（Jinja，无前端框架）
app/static/style.css  唯一的样式表
```
