"""素材处理和自动剪辑：ffmpeg 拼竖屏短视频，Pillow 画字幕。只处理文件，不碰数据库。

服务器需要：sudo apt install -y ffmpeg fonts-noto-cjk fonts-noto-core libraqm0
（ffmpeg 剪辑；字体：中文、ລາວ、ไทย；libraqm 让 ລາວ/ไทย 的元音和声调正确叠放）
"""
import io
import json
import logging
import random
import shutil
import subprocess
import tempfile
import threading
import unicodedata
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps, features

log = logging.getLogger("autopost.media")

SIZE = (1080, 1920)   # Reels / TikTok 竖屏
FPS = 30
IMAGE_SECONDS = 2.5   # 每张图停留
CLIP_SECONDS = 4.0    # 每段视频最长
FADE = 0.25

_render_lock = threading.Lock()  # 一次只剪一个，小服务器 CPU 有限


class MediaError(Exception):
    pass


def available() -> bool:
    return bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


def _run(args: list[str], timeout: int = 600):
    try:
        res = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError:
        raise MediaError("服务器没装 ffmpeg：sudo apt install -y ffmpeg")
    except subprocess.TimeoutExpired:
        raise MediaError(f"{args[0]} 超时")
    if res.returncode != 0:
        tail = "\n".join(res.stderr.strip().splitlines()[-4:])
        raise MediaError(f"{args[0]} 出错：{tail}")
    return res.stdout


# ---------------------------------------------------------------- 读信息、缩略图
def probe(path: Path) -> dict:
    """返回 {"kind": image|video, "width", "height", "duration"}；宽高已按手机视频的旋转修正。"""
    out = _run(["ffprobe", "-v", "error", "-print_format", "json", "-show_streams", "-show_format", str(path)], 60)
    data = json.loads(out)
    stream = next((s for s in data.get("streams", []) if s.get("codec_type") == "video"), None)
    if not stream:
        raise MediaError("不是图片或视频")
    w, h = int(stream.get("width") or 0), int(stream.get("height") or 0)
    rotation = 0
    for side in stream.get("side_data_list", []) or []:
        if "rotation" in side:
            rotation = int(float(side["rotation"]))
    rotation = rotation or int(float((stream.get("tags") or {}).get("rotate", 0)))
    if abs(rotation) % 180 == 90:
        w, h = h, w
    duration = float(data.get("format", {}).get("duration") or stream.get("duration") or 0)
    is_image = path.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp", ".gif"}
    if is_image:  # 照片的 EXIF 方向
        try:
            with Image.open(path) as im:
                w, h = ImageOps.exif_transpose(im).size
        except (OSError, ValueError) as e:  # 包括 UnidentifiedImageError
            raise MediaError(f"图片打不开：{e}")
    return {"kind": "image" if is_image else "video", "width": w, "height": h,
            "duration": 0.0 if is_image else round(duration, 2)}


def thumbnail(src: Path, dest: Path, kind: str):
    dest.parent.mkdir(parents=True, exist_ok=True)
    if kind == "image":
        try:
            with Image.open(src) as im:
                im = ImageOps.exif_transpose(im).convert("RGB")
                im.thumbnail((480, 480))
                im.save(dest, "JPEG", quality=82)
        except (OSError, ValueError) as e:
            raise MediaError(f"图片打不开：{e}")
        return
    for ss in ("1", "0"):  # 短于 1 秒的视频取第一帧
        try:
            _run(["ffmpeg", "-y", "-v", "error", "-ss", ss, "-i", str(src), "-frames:v", "1",
                  "-vf", "scale=480:480:force_original_aspect_ratio=decrease", str(dest)], 60)
            if dest.exists():
                return
        except MediaError:
            continue
    raise MediaError("无法生成视频缩略图")


def ai_image(path: Path, side: int = 1024) -> bytes:
    """给 AI 看的 JPEG：转正、缩到最长边 side。"""
    try:
        with Image.open(path) as im:
            im = ImageOps.exif_transpose(im).convert("RGB")
            im.thumbnail((side, side))
            buf = io.BytesIO()
            im.save(buf, "JPEG", quality=80)
            return buf.getvalue()
    except (OSError, ValueError) as e:
        raise MediaError(f"图片打不开：{e}")


def ai_frames(path: Path, duration: float, n: int = 3, side: int = 1024) -> list[bytes]:
    """视频均匀截 n 帧给 AI 看。"""
    out = []
    with tempfile.TemporaryDirectory() as tmp:
        for i in range(n):
            t = duration * (i + 0.5) / n if duration > 0 else 0
            dest = Path(tmp) / f"{i}.jpg"
            _run(["ffmpeg", "-y", "-v", "error", "-ss", f"{t:.2f}", "-i", str(path), "-frames:v", "1",
                  "-vf", f"scale={side}:{side}:force_original_aspect_ratio=decrease", str(dest)], 60)
            if dest.exists():
                out.append(dest.read_bytes())
    return out


# ---------------------------------------------------------------- 字幕
FONT_FAMILIES = {"lao": "Noto Sans Lao", "thai": "Noto Sans Thai", "cjk": "Noto Sans CJK SC"}


@lru_cache(maxsize=None)
def font_file(family: str) -> str | None:
    """用 fontconfig 找字体文件；找到的不是这个字体（被替换成别的）就返回 None。"""
    try:
        out = subprocess.run(["fc-match", "-f", "%{family}\n%{file}", f"{family}:bold"],
                             capture_output=True, text=True, timeout=10).stdout
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return None
    lines = out.splitlines()
    if len(lines) >= 2 and family.lower() in lines[0].lower():
        return lines[1]
    return None


def fonts_ready() -> bool:
    return bool(font_file(FONT_FAMILIES["cjk"]) and font_file(FONT_FAMILIES["lao"]))


def shaping_ok() -> bool:
    """ລາວ/ไทย 的元音和声调要叠在字母上，需要 libraqm（apt 包 libraqm0）。"""
    return bool(features.check("raqm"))


def _script(ch: str) -> str:
    cp = ord(ch)
    if 0x0E80 <= cp <= 0x0EFF:
        return "lao"
    if 0x0E00 <= cp <= 0x0E7F:
        return "thai"
    return "cjk"


@lru_cache(maxsize=32)
def _font(script: str, size: int):
    path = font_file(FONT_FAMILIES[script]) or font_file(FONT_FAMILIES["cjk"])
    if not path:
        raise MediaError("服务器缺字体：sudo apt install -y fonts-noto-cjk fonts-noto-core")
    layout = ImageFont.Layout.RAQM if features.check("raqm") else ImageFont.Layout.BASIC
    return ImageFont.truetype(path, size, layout_engine=layout)


def _runs(text: str) -> list[tuple[str, str]]:
    """按文字切段：[(script, 文字)]。组合符号（ລາວ/ไทย 的元音、声调）跟着前一个字。"""
    runs: list[tuple[str, str]] = []
    for ch in text:
        s = runs[-1][0] if runs and (unicodedata.category(ch).startswith("M") or ch == " ") else _script(ch)
        if runs and runs[-1][0] == s:
            runs[-1] = (s, runs[-1][1] + ch)
        else:
            runs.append((s, ch))
    return runs


def _width(text: str, size: int) -> float:
    return sum(_font(s, size).getlength(t) for s, t in _runs(text))


def _tokens(text: str) -> list[str]:
    """断行单位：一个字（连同它的组合符号）、一个英文单词或数字、一个空格。"""
    toks: list[str] = []
    for ch in text:
        if toks and unicodedata.category(ch).startswith("M"):
            toks[-1] += ch
        elif toks and ch.isascii() and ch.isalnum() and toks[-1][-1:].isascii() and toks[-1][-1:].isalnum():
            toks[-1] += ch
        else:
            toks.append(ch)
    return toks


def wrap(text: str, size: int, max_width: float) -> list[str]:
    lines: list[str] = []
    for para in text.splitlines():
        line = ""
        for tok in _tokens(para.strip()):
            if line and _width(line + tok, size) > max_width:
                lines.append(line.rstrip())
                line = "" if tok == " " else tok
            else:
                line += tok
        if line.strip():
            lines.append(line.rstrip())
    return lines


def text_card(text: str, dest: Path, width: int, size: int, max_lines: int = 4) -> tuple[int, int]:
    """把字幕画成透明 PNG（白字 + 半透明黑底），返回图片大小。"""
    pad, gap = int(size * 0.35), int(size * 0.25)
    lines = wrap(text, size, width * 0.84 - 2 * pad)[:max_lines]
    if not lines:
        raise MediaError("字幕是空的")
    line_h = int(size * 1.45)
    h = len(lines) * (line_h + 2 * pad) + (len(lines) - 1) * gap
    img = Image.new("RGBA", (width, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    y = 0
    for line in lines:
        w = _width(line, size)
        x0 = (width - w) / 2
        draw.rounded_rectangle((x0 - pad, y, x0 + w + pad, y + line_h + 2 * pad), radius=pad, fill=(0, 0, 0, 165))
        x, baseline = x0, y + pad + size * 1.1
        for script, part in _runs(line):
            font = _font(script, size)
            draw.text((x, baseline), part, font=font, fill=(255, 255, 255, 255), anchor="ls")
            x += font.getlength(part)
        y += line_h + 2 * pad + gap
    dest.parent.mkdir(parents=True, exist_ok=True)
    img.save(dest)
    return img.size


# ---------------------------------------------------------------- 剪辑
def _frame_filter(w: int, h: int, src_w: int, src_h: int, d: float, moving: bool, direction: int) -> str:
    """把一段素材变成 w×h：接近竖屏的铺满裁切（图片慢慢平移），横的放中间、背景用模糊放大的自己。"""
    fade = f"fade=t=in:st=0:d={FADE},fade=t=out:st={max(d - FADE, 0):.2f}:d={FADE}"
    tail = f"fps={FPS},setsar=1,format=yuv420p,{fade}"
    if src_w and src_h and src_w / src_h > 0.8:  # 横图/方图
        return (f"split[a][b];[a]scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},"
                f"boxblur=20:2,eq=brightness=-0.08[bg];[b]scale={w}:{h}:force_original_aspect_ratio=decrease[fg];"
                f"[bg][fg]overlay=(W-w)/2:(H-h)/2,{tail}")
    if moving:  # 竖图：放大 8% 后慢慢平移
        bw, bh = int(w * 1.08) // 2 * 2, int(h * 1.08) // 2 * 2
        x = f"(iw-ow)*t/{d:.2f}" if direction > 0 else f"(iw-ow)*(1-t/{d:.2f})"
        return (f"scale={bw}:{bh}:force_original_aspect_ratio=increase,crop={bw}:{bh},"
                f"crop={w}:{h}:x='{x}':y='(ih-oh)/2',{tail}")
    return f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},{tail}"


def _segment(item: dict, dest: Path, w: int, h: int, d: float, index: int):
    src = Path(item["path"])
    if item["kind"] == "image":
        # 先按 EXIF 摆正并转成普通 JPEG，避免 ffmpeg 不认方向
        fixed = dest.with_suffix(".jpg")
        with Image.open(src) as im:
            ImageOps.exif_transpose(im).convert("RGB").save(fixed, "JPEG", quality=92)
        inputs = ["-loop", "1", "-t", f"{d:.2f}", "-i", str(fixed)]
        vf = _frame_filter(w, h, item.get("width", 0), item.get("height", 0), d, True, 1 if index % 2 else -1)
    else:
        total = float(item.get("duration") or 0)
        start = random.uniform(0.3, max(total - d - 0.3, 0.3)) if total > d + 0.6 else 0
        inputs = ["-ss", f"{start:.2f}", "-t", f"{d:.2f}", "-i", str(src)]
        vf = _frame_filter(w, h, item.get("width", 0), item.get("height", 0), d, False, 0)
    _run(["ffmpeg", "-y", "-v", "error", *inputs, "-filter_complex", vf, "-an", "-r", str(FPS),
          "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-threads", "2", "-t", f"{d:.2f}", str(dest)])


def plan(items: list[dict], target: float = 15.0) -> list[tuple[dict, float]]:
    """决定每个素材用多久，总长大约 target 秒（素材少时按实际长度，至少 3 秒）。"""
    out: list[tuple[dict, float]] = []
    total = 0.0
    for item in items:
        if total >= target:
            break
        if item["kind"] == "image":
            d = IMAGE_SECONDS
        else:
            d = min(CLIP_SECONDS, float(item.get("duration") or 0))
            if d < 1.0:
                continue
        out.append((item, d))
        total += d
    if out and total < 3.0:  # Reels 至少 3 秒
        item, d = out[-1]
        if item["kind"] == "image":
            out[-1] = (item, d + 3.0 - total)
    return out


def make_reel(items: list[dict], dest: Path, hook: str = "", music: Path | None = None,
              size: tuple[int, int] = SIZE, target: float = 15.0) -> float:
    """items: [{"path", "kind", "width", "height", "duration"}]。生成 mp4，返回时长（秒）。"""
    if not available():
        raise MediaError("服务器没装 ffmpeg：sudo apt install -y ffmpeg")
    parts = plan(items, target)
    if not parts:
        raise MediaError("没有可用的素材（视频太短或文件损坏）")
    w, h = size
    with _render_lock, tempfile.TemporaryDirectory(prefix="autopost-") as tmp:
        tmpd = Path(tmp)
        segs = []
        for i, (item, d) in enumerate(parts):
            seg = tmpd / f"seg{i:02d}.mp4"
            _segment(item, seg, w, h, d, i)
            segs.append(seg)
        listing = tmpd / "list.txt"
        listing.write_text("".join(f"file '{s}'\n" for s in segs))
        joined = tmpd / "joined.mp4"
        _run(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(listing), "-c", "copy", str(joined)])
        total = sum(d for _, d in parts)

        args = ["ffmpeg", "-y", "-v", "error", "-i", str(joined)]
        filters, vlabel = [], "[0:v]"
        if hook.strip() and fonts_ready():
            card = tmpd / "hook.png"
            _, ch = text_card(hook, card, w, size=max(int(w * 0.058), 14))
            args += ["-i", str(card)]
            y = int(h * 0.16)  # 避开顶部标签栏和底部文案区
            filters.append(f"[0:v][1:v]overlay=0:{y}[v]")
            vlabel = "[v]"
        elif hook.strip():
            log.warning("缺字体，视频不加字幕")
        audio_in = sum(1 for a in args if a == "-i")  # 音频是下一个输入
        if music and music.exists():
            args += ["-stream_loop", "-1", "-i", str(music)]
            filters.append(f"[{audio_in}:a]atrim=0:{total:.2f},asetpts=N/SR/TB,"
                           f"afade=t=in:st=0:d=0.5,afade=t=out:st={max(total - 1.5, 0):.2f}:d=1.5,volume=0.8[a]")
        else:
            args += ["-f", "lavfi", "-t", f"{total:.2f}", "-i", "anullsrc=r=44100:cl=stereo"]
            filters.append(f"[{audio_in}:a]anull[a]")
        args += ["-filter_complex", ";".join(filters), "-map", vlabel, "-map", "[a]",
                 "-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-threads", "2", "-pix_fmt", "yuv420p",
                 "-r", str(FPS), "-c:a", "aac", "-b:a", "128k", "-ar", "44100", "-t", f"{total:.2f}",
                 "-movflags", "+faststart", str(dest)]
        if vlabel == "[0:v]":  # 没有字幕时不需要视频滤镜
            i = args.index("-map")
            args[i + 1] = "0:v"
        _run(args)
    return round(total, 2)
