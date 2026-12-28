#!/usr/bin/env python3
# -*- coding: utf-8 -*-
r"""按用户账号的封面模板出一张 1080×1440 封面：抽帧 + 左上「Day NN」+ 黄色大字标题。

模板来源：2026-12-14 用户抖音作品页实测（Day 53–62 那面墙）——
白色大「Day NN」（抖音美好体 118px、无描边不倾斜）在左上；
标题用剪映/抖音基础字体「新青年体」100px，黄字 #FFD84D、橙描边 #E27E34 + 暖橙发光，
居中压在画面上部。旧版 DouyinSans + 黑描边 + 斜切已对不上，别再用。

用法：
    python scripts/make_cover.py "成片.mp4" --day 62 --title "知识库到底该放什么" --out 封面.jpg
    # 标题要手动断行就用 |：
    python scripts/make_cover.py "成片.mp4" --day 62 --title "知识库到底|该放什么" --out 封面.jpg
    # 换一帧（默认 1.0s）：
    python scripts/make_cover.py "成片.mp4" --day 62 --title "..." --time 3.5 --out 封面.jpg

判据：标题每行 ≤9 字（超了自动缩字号，再超会警告）；「Day NN」和标题都不压脸；
输出 1080×1440、<500KB。
"""
import argparse
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL_ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)

try:
    import _env as _E
    FF = _E.FFMPEG
    FFPROBE = _E.FFPROBE
except Exception:
    FF = FFPROBE = ""

FONT_CANDIDATES = [
    os.environ.get("CAP_FONT", ""),
    os.path.join(SKILL_ROOT, "vendor", "fonts", "XinQingNianTi.ttf"),
    os.path.join(SKILL_ROOT, "vendor", "fonts", "新青年体.ttf"),
    os.path.join(SKILL_ROOT, "vendor", "fonts", "DouyinSansBold.ttf"),
    r"C:\Windows\Fonts\msyhbd.ttc",
]
DAY_FONT_CANDIDATES = [
    os.environ.get("CAP_DAY_FONT", ""),
    os.path.join(SKILL_ROOT, "vendor", "fonts", "DouyinSansBold.ttf"),
    r"C:\Windows\Fonts\msyhbd.ttc",
]
EDGE_CANDIDATES = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
]
FONT_NAME = "TitleFont"
DAY_FONT_NAME = "DayFont"
YELLOW = "#FFD84D"
OUTLINE = "#E27E34"
W, H = 1080, 1440


def log(m):
    print(m, file=sys.stderr, flush=True)


def first_file(paths):
    for p in paths:
        if p and os.path.isfile(p):
            return p
    return ""


FONT = first_file(FONT_CANDIDATES)
DAY_FONT = first_file(DAY_FONT_CANDIDATES)
EDGE = first_file(EDGE_CANDIDATES)


def probe(path):
    out = subprocess.run(
        [FFPROBE or "ffprobe", "-v", "error", "-select_streams", "v:0",
         "-show_entries", "stream=width,height", "-of", "csv=p=0:s=x", path],
        capture_output=True, text=True).stdout.strip()
    w, h = out.split("x")[:2]
    return int(w), int(h)


def grab(video, t, out_jpg, y_ratio=0.06):
    """抽一帧、铺满 1080 宽、再上下裁到 1080×1440。"""
    sw, sh = probe(video)
    scaled_h = round(sh * W / sw)
    if scaled_h >= H:
        extra = scaled_h - H
        y = max(0, int(extra * y_ratio))
        vf = f"scale={W}:-1,crop={W}:{H}:0:{y}"
    else:
        vf = f"scale={W}:-1,pad={W}:{H}:0:0:black"
    subprocess.run([FF or "ffmpeg", "-v", "error", "-y", "-ss", f"{t:.3f}", "-i", video,
                    "-frames:v", "1", "-vf", vf, "-q:v", "2", out_jpg], check=True)


def wrap(title, limit=9):
    """没写 | 就自己断行，尽量匀（9 字 → 5+4，不是 8+1）。"""
    n = len(title)
    if n <= limit:
        return [title]
    lines = (n + limit - 1) // limit
    per = (n + lines - 1) // lines
    return [title[i:i + per] for i in range(0, n, per)]


def html(path, bg, day, lines):
    longest = max(len(l) for l in lines)
    # 新青年体：100px 时每字约 86px（实测 Day 62 那面墙）；宽度按 960px 收，超了自动缩
    fs = min(100, int(960 / (longest * 0.86)))
    if len(lines) > 3:
        fs = min(fs, 300 // len(lines))
    body = "".join(f'<div class="t">{l}</div>' for l in lines)
    font_src = FONT.replace("\\", "/")
    day_font_src = DAY_FONT.replace("\\", "/")
    doc = f"""<!doctype html><html><head><meta charset="utf-8"><style>
@font-face {{ font-family: {FONT_NAME}; src: url('file:///{font_src}'); }}
@font-face {{ font-family: {DAY_FONT_NAME}; src: url('file:///{day_font_src}'); }}
* {{ margin:0; padding:0; box-sizing:border-box; }}
body {{ width:{W}px; height:{H}px; overflow:hidden; background:#000; }}
.bg {{ position:absolute; inset:0; background:url('{bg}') center/cover no-repeat; }}
.day {{ position:absolute; left:26px; top:32px; font-family:{DAY_FONT_NAME};
        font-size:118px; line-height:1; color:#fff; letter-spacing:0; }}
.box {{ position:absolute; left:24px; right:24px; top:{130 if day else 90}px;
        text-align:center; line-height:1; }}
.t {{ font-family:{FONT_NAME}; font-size:{fs}px; line-height:1; color:{YELLOW};
      -webkit-text-stroke:8px {OUTLINE}; paint-order:stroke fill;
      text-shadow:0 0 16px rgba(255,128,36,.85), 0 0 5px rgba(255,160,60,.55);
      white-space:nowrap; }}
</style></head><body>
<div class="bg"></div>
<div class="day">Day {day}</div>
<div class="box">{body}</div>
</body></html>"""
    open(path, "w", encoding="utf-8").write(doc)


def shoot(page, png):
    subprocess.run([EDGE, "--headless=new", "--disable-gpu",
                    "--allow-file-access-from-files", "--hide-scrollbars",
                    f"--window-size={W},{H}", f"--screenshot={png}",
                    "file:///" + page.replace("\\", "/").lstrip("/")],
                   capture_output=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("video")
    ap.add_argument("--day", default="", help="Day 编号；不给就不画左上角那行")
    ap.add_argument("--title", required=True, help="封面标题，| 手动换行")
    ap.add_argument("--time", type=float, default=1.0, help="抽第几秒的帧，默认 1.0")
    ap.add_argument("--frame-y", type=float, default=0.06, help="裁切时上边留多少（0–1）")
    ap.add_argument("--out", required=True)
    a = ap.parse_args()

    if not FONT:
        sys.exit("找不到标题字体：给 CAP_FONT 环境变量指一个 ttf，或把 XinQingNianTi.ttf 放进 vendor/fonts")
    if not DAY_FONT:
        sys.exit("找不到 Day 号字体：给 CAP_DAY_FONT 环境变量指一个 ttf，或把 DouyinSansBold.ttf 放进 vendor/fonts")
    if not EDGE:
        sys.exit("找不到 Edge（无头截图要用）：装 Edge，或改 EDGE_CANDIDATES")
    if not FF:
        sys.exit("[缺少 ffmpeg] 运行一次： python scripts/setup_ffmpeg.py")

    tmp = tempfile.mkdtemp(prefix="cover_")
    frame = os.path.join(tmp, "frame.jpg")
    grab(a.video, a.time, frame, a.frame_y)

    lines = [l.strip() for l in a.title.split("|") if l.strip()]
    if "|" not in a.title:
        lines = wrap(a.title)
    for l in lines:
        if len(l) > 9:
            log(f"警告：标题这行 {len(l)} 字，字号会自动缩")

    page = os.path.join(tmp, "cover.html")
    png = os.path.join(tmp, "cover.png")
    html(page, frame.replace("\\", "/"), a.day, lines)
    shoot(page, png)
    if not os.path.exists(png):
        sys.exit("Edge 没出图，检查路径或 Edge 是否可用")
    subprocess.run([FF, "-v", "error", "-y", "-i", png, "-q:v", "2", a.out], check=True)
    kb = os.path.getsize(a.out) // 1024
    log(f"写出 {a.out}（{W}x{H}, {kb}KB）")


if __name__ == "__main__":
    main()
