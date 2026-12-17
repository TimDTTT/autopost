"""用 AI 批量生成帖子文案（任何 OpenAI 兼容接口都可以）。"""
import json
import re

from . import config, http


class AIError(Exception):
    pass


def enabled() -> bool:
    return bool(config.AI_BASE_URL and config.AI_API_KEY and config.AI_MODEL)


PROMPT = """你是一家店的社交媒体运营，帮它写 Facebook 和 TikTok 帖子。

店铺：{name}
店铺介绍和事实（只能用这些事实，不要编造价格、优惠或地址）：
{description}
语气：{tone}
每条帖子要用这些语言写，按顺序分段，每种语言一段：{languages}

这次的主题/要求：{topic}

请写 {count} 条不同角度的帖子。要求：
- 第一句就要抓人
- 每条 300 字以内，结尾带 2 到 4 个合适的 hashtag
- 如果需要真实信息但上面没给（比如具体价格），用【待补充：xxx】标出来
只输出一个 JSON 字符串数组，例如 ["帖子1", "帖子2"]，不要输出其他内容。"""


def _parse(content: str) -> list[str]:
    content = content.strip()
    m = re.search(r"\[.*\]", content, re.S)
    if m:
        try:
            items = json.loads(m.group(0))
            return [str(x).strip() for x in items if str(x).strip()]
        except json.JSONDecodeError:
            pass
    raise AIError("AI 返回的内容不是 JSON 数组：" + content[:300])


def generate(client: dict, topic: str, count: int = 5) -> list[str]:
    if not enabled():
        raise AIError("还没配置 AI：请在 .env 里填 AI_BASE_URL、AI_API_KEY、AI_MODEL")
    prompt = PROMPT.format(
        name=client["name"],
        description=client.get("description") or "（无）",
        tone=client.get("tone") or "亲切、简洁",
        languages=client.get("languages") or "中文",
        topic=topic or "日常推广",
        count=max(1, min(int(count), 20)),
    )
    with http.client(timeout=180) as c:
        resp = c.post(f"{config.AI_BASE_URL}/chat/completions",
                      headers={"Authorization": f"Bearer {config.AI_API_KEY}"},
                      json={"model": config.AI_MODEL,
                            "messages": [{"role": "user", "content": prompt}],
                            "temperature": 0.8})
    if resp.status_code >= 400:
        raise AIError(f"AI 接口出错：HTTP {resp.status_code} {resp.text[:300]}")
    try:
        content = resp.json()["choices"][0]["message"]["content"]
    except (KeyError, IndexError, ValueError):
        raise AIError("AI 接口返回格式不对：" + resp.text[:300])
    return _parse(content)


REPLY_PROMPT = """你是「{name}」的 Facebook Messenger 客服，替店家回复客户消息。

店铺资料（只能根据这些事实回答，绝对不要编造价格、库存、优惠、地址或营业时间）：
{description}

店家给你的额外规则：
{instructions}

回复要求：
- 用客户使用的语言回复（中文、ລາວ、ไทย、English 等），客户用什么语言你就用什么语言
- 简短、亲切、像真人店员，一般 1 到 3 句话，不要用 markdown
- 如果客户问的事情资料里没有、要下单/预订/付款、要投诉、或者要求找真人，礼貌地说会让工作人员尽快回复，并把 handoff 设为 true
- 只输出 JSON：{{"reply": "要发给客户的话", "handoff": true 或 false}}"""


def reply(client: dict, history: list[dict]) -> tuple[str, bool]:
    """根据对话记录生成一条回复。history 是 [{"sender": ..., "text": ...}]，按时间顺序。"""
    if not enabled():
        raise AIError("AI 未配置")
    system = REPLY_PROMPT.format(
        name=client["name"],
        description=client.get("description") or "（无）",
        instructions=client.get("reply_instructions") or "（无）",
    )
    messages = [{"role": "system", "content": system}]
    for m in history:
        if not m.get("text") or m["sender"] == "error":
            continue
        role = "user" if m["sender"] == "customer" else "assistant"
        content = m["text"] if role == "user" else json.dumps({"reply": m["text"], "handoff": False},
                                                             ensure_ascii=False)
        messages.append({"role": role, "content": content})
    with http.client(timeout=90) as c:
        resp = c.post(f"{config.AI_BASE_URL}/chat/completions",
                      headers={"Authorization": f"Bearer {config.AI_API_KEY}"},
                      json={"model": config.AI_MODEL, "messages": messages, "temperature": 0.4})
    if resp.status_code >= 400:
        raise AIError(f"AI 接口出错：HTTP {resp.status_code} {resp.text[:300]}")
    try:
        content = resp.json()["choices"][0]["message"]["content"].strip()
    except (KeyError, IndexError, ValueError):
        raise AIError("AI 接口返回格式不对：" + resp.text[:300])
    m = re.search(r"\{.*\}", content, re.S)
    if m:
        try:
            data = json.loads(m.group(0))
            text = str(data.get("reply", "")).strip()
            if text:
                return text, bool(data.get("handoff"))
        except json.JSONDecodeError:
            pass
    # AI 没按格式输出时，直接把文字当回复
    if not content:
        raise AIError("AI 返回了空内容")
    return content, False


COMMENT_PROMPT = """你是「{name}」的 Facebook 主页小编，替店家回复帖子下面的评论。

店铺资料（只能根据这些事实回答，绝对不要编造价格、库存、优惠、地址或营业时间）：
{description}

店家给你的额外规则：
{instructions}

评论所在的帖子：
{post}

你可以做两件事：
- reply：在评论下公开回复。简短、亲切，1 到 2 句，用评论者的语言
- dm：私信评论者。客户问价格、详情、怎么预订/购买时，把资料里有的详细信息放进私信，公开回复只说“已私信您”之类的话

规则：
- 用评论者使用的语言（中文、ລາວ、ไทย、English 等）
- 纯表情、点赞、“谢谢”、广告、和店铺无关的评论：reply 和 dm 都留空
- 投诉、负面评价、要找真人：reply 只写一句礼貌的话，dm 留空，handoff 设为 true
- 资料里没有的信息不要回答，可以在私信里说工作人员会尽快联系
- 不要用 markdown
- 只输出 JSON：{{"reply": "公开回复或空字符串", "dm": "私信或空字符串", "handoff": true 或 false}}"""


def comment_reply(client: dict, comment: str, post_text: str = "") -> tuple[str, str, bool]:
    """为一条评论生成 (公开回复, 私信, 是否需要人工)。空字符串 = 不发。"""
    if not enabled():
        raise AIError("AI 未配置")
    system = COMMENT_PROMPT.format(
        name=client["name"],
        description=client.get("description") or "（无）",
        instructions=client.get("reply_instructions") or "（无）",
        post=(post_text or "（未知）")[:1500],
    )
    with http.client(timeout=90) as c:
        resp = c.post(f"{config.AI_BASE_URL}/chat/completions",
                      headers={"Authorization": f"Bearer {config.AI_API_KEY}"},
                      json={"model": config.AI_MODEL, "temperature": 0.4,
                            "messages": [{"role": "system", "content": system},
                                         {"role": "user", "content": comment}]})
    if resp.status_code >= 400:
        raise AIError(f"AI 接口出错：HTTP {resp.status_code} {resp.text[:300]}")
    try:
        content = resp.json()["choices"][0]["message"]["content"].strip()
    except (KeyError, IndexError, ValueError):
        raise AIError("AI 接口返回格式不对：" + resp.text[:300])
    m = re.search(r"\{.*\}", content, re.S)
    try:
        data = json.loads(m.group(0)) if m else None
    except json.JSONDecodeError:
        data = None
    if not isinstance(data, dict):
        raise AIError("AI 返回的内容不是 JSON：" + content[:300])  # 评论是公开的，格式不对宁可不回
    return (str(data.get("reply") or "").strip(), str(data.get("dm") or "").strip(),
            bool(data.get("handoff")))



VIDEO_PROMPT = """你是一家店的短视频运营，给一条 Reels / TikTok 竖屏短视频写文字。视频是用店铺自己的照片和视频剪的。

店铺：{name}
店铺介绍和事实（只能用这些事实，不要编造价格、优惠或地址）：
{description}
语气：{tone}
语言（按顺序，每种语言一段）：{languages}
这次的主题：{topic}

要写两样东西：
- hook：叠在视频上的大字，第一秒就要让人停下来。每种语言一行，每行不超过 14 个字
- caption：发布时的文案，2 到 4 句，结尾带 3 到 5 个 hashtag
资料里没有的具体信息（价格等）不要写。
只输出 JSON：{{"hook": "...", "caption": "..."}}"""


def video_copy(client: dict, topic: str = "") -> tuple[str, str]:
    """给自动剪辑的视频写 (叠字 hook, 发布文案)。"""
    if not enabled():
        raise AIError("AI 未配置")
    prompt = VIDEO_PROMPT.format(
        name=client["name"], description=client.get("description") or "（无）",
        tone=client.get("tone") or "亲切、简洁", languages=client.get("languages") or "中文",
        topic=topic or "介绍这家店，吸引本地人关注")
    with http.client(timeout=120) as c:
        resp = c.post(f"{config.AI_BASE_URL}/chat/completions",
                      headers={"Authorization": f"Bearer {config.AI_API_KEY}"},
                      json={"model": config.AI_MODEL, "temperature": 0.9,
                            "messages": [{"role": "user", "content": prompt}]})
    if resp.status_code >= 400:
        raise AIError(f"AI 接口出错：HTTP {resp.status_code} {resp.text[:300]}")
    try:
        content = resp.json()["choices"][0]["message"]["content"].strip()
    except (KeyError, IndexError, ValueError):
        raise AIError("AI 接口返回格式不对：" + resp.text[:300])
    m = re.search(r"\{.*\}", content, re.S)
    try:
        data = json.loads(m.group(0)) if m else {}
    except json.JSONDecodeError:
        data = {}
    hook, caption = str(data.get("hook") or "").strip(), str(data.get("caption") or "").strip()
    if not caption:
        raise AIError("AI 返回的内容不对：" + content[:300])
    return hook, caption
