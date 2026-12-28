# -*- coding: utf-8 -*-
"""素材体检：处理之前先看这条视频有没有被压缩过。

用法：
    python scripts/inspect.py 视频.mp4
    python scripts/inspect.py work/in/*.mp4
"""

import json
import os
import subprocess
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)

import _env

_env.require()


def probe(path):
    r = subprocess.run([_env.FFPROBE, "-v", "error", "-show_format", "-show_streams",
                        "-of", "json", path],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        return None
    return json.loads(r.stdout)


def num(v, d=0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return d


def check(path):
    info = probe(path)
    if not info:
        print(f"[读不出] {path}")
        return
    v = next((s for s in info["streams"] if s["codec_type"] == "video"), {})
    a = next((s for s in info["streams"] if s["codec_type"] == "audio"), {})
    f = info.get("format", {})
    tags = {k.lower(): v2 for k, v2 in (f.get("tags") or {}).items()}

    size_mb = num(f.get("size")) / 1048576
    dur = num(f.get("duration"))
    vb = num(v.get("bit_rate")) / 1000
    ab = num(a.get("bit_rate")) / 1000
    w, h = int(num(v.get("width"))), int(num(v.get("height")))
    short = min(w, h) if w and h else 0
    sr = int(num(a.get("sample_rate")))
    ch = int(num(a.get("channels")))
    enc = (tags.get("encoder") or "").strip()

    print(f"\n{os.path.basename(path)}")
    print(f"  时长 {dur:.1f}s ／ 体积 {size_mb:.1f} MB ／ 总码率 {num(f.get('bit_rate')) / 1000:.0f} kbps")
    print(f"  画面 {w}x{h} {v.get('codec_name', '?')} ／ 视频码率 {vb:.0f} kbps")
    print(f"  音频 {a.get('codec_name', '?')} {sr}Hz {ch}声道 ／ 音频码率 {ab:.0f} kbps")
    if enc:
        print(f"  封装标记 encoder={enc}")

    problems = []
    if ab and ab < 96:
        problems.append(f"音频只有 {ab:.0f} kbps，编码噪声本身就构得成底噪")
    if sr and sr == 44100 and ch == 1:
        problems.append("44.1kHz 单声道是网络传输的转码参数，手机原录一般不是这样")
    if short and short <= 720:
        problems.append(f"短边只有 {short}px，画质已经被降过")
    if "lavf" in enc.lower():
        problems.append("encoder=Lavf 说明经过 ffmpeg 系工具重封装或转码")

    if problems:
        print("  判定：这条素材已经被压缩过")
        for p in problems:
            print("    · " + p)
        print("    → 降噪只能救到一定程度；要真正干净，得传原始文件（数据线 / LocalSend / 云盘原件）")
    else:
        print("  判定：看起来是原始素材，可以直接处理")


if __name__ == "__main__":
    files = sys.argv[1:]
    if not files:
        files = [os.path.join(_env.IN_DIR, n) for n in sorted(os.listdir(_env.IN_DIR))
                 if os.path.splitext(n)[1].lower() in (".mp4", ".mov", ".m4v")]
    if not files:
        print("给个文件路径，或把视频放进 work/in/")
        raise SystemExit(1)
    for p in files:
        if os.path.isfile(p):
            check(p)
        else:
            print(f"[跳过] 找不到 {p}")
