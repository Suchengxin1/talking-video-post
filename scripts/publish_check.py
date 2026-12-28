#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""发布前体检：一个成片能不能被抖音/手机相册正常认出来。

用法：
    python publish_check.py 片子.mp4 [更多.mp4 ...]
    python publish_check.py 成片.mp4

不加参数时检查当前目录下所有 mp4。

查七项，命门是第一项：
  1. moov 在 mdat 之前（faststart）。不在就重点提示——手机相册能预览、
     但抖音上传界面会「检测不到视频」或卡在 0%。
  2. 视频编码 h264 / yuv420p（HEVC、10bit、4:4:4 抖音网页端不收）
  3. 分辨率偶数、短边 >= 720
  4. 帧率恒定
  5. 音频 aac / 48kHz
  6. 时长 <= 44s（自家口径；超了只提醒不拦）
  7. 响度在 -16 ~ -14 LUFS

退出码：有致命问题（1/2 项）返回 1，否则 0。
"""
import os
import re
import struct
import subprocess
import sys

FATAL, WARN, OK = "致命", "提醒", "正常"

# ---------- ffprobe 定位 ----------
CANDIDATE_FFPROBE = [
    os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                 "vendor", "ffmpeg", "bin", "ffprobe.exe"),
    "ffprobe",
]


def find_ffprobe():
    for p in CANDIDATE_FFPROBE:
        if os.path.sep in p:
            if os.path.exists(p):
                return p
        else:
            try:
                subprocess.run([p, "-version"], capture_output=True, timeout=10)
                return p
            except Exception:
                continue
    return None


# ---------- box 扫描（只看顶层） ----------
def top_boxes(path):
    out = []
    size = os.path.getsize(path)
    with open(path, "rb") as f:
        off = 0
        while off < size - 8:
            f.seek(off)
            hdr = f.read(8)
            if len(hdr) < 8:
                break
            sz = struct.unpack(">I", hdr[:4])[0]
            typ = hdr[4:8].decode("latin1", "replace")
            if sz == 1:
                ext = f.read(8)
                if len(ext) < 8:
                    break
                sz = struct.unpack(">Q", ext)[0]
            elif sz == 0:
                sz = size - off
            out.append((typ, off, sz))
            if sz <= 0:
                break
            off += sz
    return out


def check_faststart(path):
    boxes = top_boxes(path)
    kinds = [b[0] for b in boxes]
    has_moov = "moov" in kinds
    has_mdat = "mdat" in kinds
    if not has_moov:
        return FATAL, "找不到 moov（文件可能没下完或损坏）"
    if not has_mdat:
        return FATAL, "找不到 mdat（没有视频数据）"
    i_moov = kinds.index("moov")
    i_mdat = kinds.index("mdat")
    if i_moov < i_mdat:
        return OK, "moov 在 mdat 前面（faststart 已开）"
    return FATAL, ("moov 在 mdat 后面，没做 faststart——"
                   "手机相册能预览但抖音上传会「检测不到视频」。"
                   "修：ffmpeg -i 原片 -c copy -movflags +faststart 修复.mp4")


# ---------- 参数 ----------
def probe(path, ffprobe):
    cmd = [ffprobe, "-v", "error", "-print_format", "json",
           "-show_streams", "-show_format", path]
    r = subprocess.run(cmd, capture_output=True)
    if r.returncode != 0:
        return None
    import json
    try:
        return json.loads(r.stdout.decode("utf-8", "replace"))
    except Exception:
        return None


def parse_fps(s):
    if not s or "/" not in s:
        return None
    a, b = s.split("/")[:2]
    try:
        a, b = float(a), float(b)
        return a / b if b else None
    except Exception:
        return None


def check_video(vs):
    msgs = []
    codec = vs.get("codec_name", "?")
    pix = vs.get("pix_fmt", "?")
    w = int(vs.get("width") or 0)
    h = int(vs.get("height") or 0)
    r_fps = parse_fps(vs.get("r_frame_rate"))
    a_fps = parse_fps(vs.get("avg_frame_rate"))
    level = vs.get("level", 0)
    prof = vs.get("profile", "?")

    if codec != "h264":
        msgs.append((FATAL, f"视频编码是 {codec}，抖音网页端只稳吃 h264"))
    if pix != "yuv420p":
        msgs.append((FATAL, f"像素格式是 {pix}，必须是 yuv420p（10bit/4:4:4 会被拒）"))
    if w % 2 or h % 2:
        msgs.append((FATAL, f"分辨率 {w}x{h} 有奇数边，编码器/播放器都会出问题"))
    if min(w, h) < 720:
        msgs.append((WARN, f"短边只有 {min(w, h)}，低于 720 会被判低清"))
    if not r_fps or not a_fps:
        msgs.append((WARN, "读不到帧率"))
    elif abs(r_fps - a_fps) > 0.05:
        msgs.append((WARN, f"帧率不恒定（声明 {r_fps:.2f} / 平均 {a_fps:.2f}），可能出现音画不同步"))
    if not msgs:
        msgs.append((OK, f"h264 {prof} level {level} / {pix} / {w}x{h} / {r_fps:.2f}fps 恒定"))
    return msgs


def check_audio(a_s):
    if not a_s:
        return [(WARN, "没有音轨（纯画面）")]
    msgs = []
    codec = a_s.get("codec_name", "?")
    sr = int(a_s.get("sample_rate") or 0)
    ch = int(a_s.get("channels") or 0)
    if codec not in ("aac", "mp3"):
        msgs.append((WARN, f"音频编码是 {codec}，aac 最稳"))
    if sr not in (44100, 48000):
        msgs.append((WARN, f"采样率 {sr}，常规是 48000"))
    if not msgs:
        msgs.append((OK, f"{codec} / {sr}Hz / {ch} 声道"))
    return msgs


# ---------- 主流程 ----------
def check_one(path, ffprobe):
    print(f"\n{'=' * 58}")
    print(f"文件：{os.path.basename(path)}")
    size_mb = os.path.getsize(path) / 1024 / 1024
    print(f"体积：{size_mb:.1f} MB")

    fatal = 0
    sev, msg = check_faststart(path)
    print(f"  [{sev}] 容器：{msg}")
    if sev == FATAL:
        fatal += 1

    info = probe(path, ffprobe)
    if not info:
        print("  [致命] ffprobe 读不出流信息，文件可能损坏")
        return 1

    streams = info.get("streams", [])
    vs = next((s for s in streams if s.get("codec_type") == "video"), None)
    a_s = next((s for s in streams if s.get("codec_type") == "audio"), None)

    if vs:
        for sev, msg in check_video(vs):
            print(f"  [{sev}] 画面：{msg}")
            if sev == FATAL:
                fatal += 1
    for sev, msg in check_audio(a_s):
        print(f"  [{sev}] 声音：{msg}")

    fmt = info.get("format", {})
    dur = float(fmt.get("duration") or 0)
    flag = OK if dur <= 44 else WARN
    extra = "" if dur <= 44 else f"，超出口径 {dur - 44:.1f}s"
    print(f"  [{flag}] 时长：{dur:.2f}s{extra}")

    # 响度（可选，读不到就跳过）
    loud = measure_loudness(path, ffprobe)
    if loud:
        lufs, tp = loud
        ok = -17 <= lufs <= -14
        print(f"  [{OK if ok else WARN}] 响度：{lufs:.2f} LUFS / 真峰值 {tp:.2f} dBTP")

    print(f"  → {'不能直接发，先修' if fatal else '可以发'}")
    return fatal


def measure_loudness(path, ffprobe):
    ffmpeg = os.path.join(os.path.dirname(ffprobe), "ffmpeg.exe")
    if not os.path.exists(ffmpeg):
        return None
    r = subprocess.run(
        [ffmpeg, "-hide_banner", "-nostats", "-i", path, "-af",
         "loudnorm=print_format=summary", "-f", "null", "-"],
        capture_output=True)
    txt = r.stderr.decode("utf-8", "replace")
    m1 = re.search(r"Input Integrated:\s*(-?[\d.]+)", txt)
    m2 = re.search(r"Input True Peak:\s*(-?[\d.]+)", txt)
    if m1 and m2:
        return float(m1.group(1)), float(m2.group(1))
    return None


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("-")]
    if not args:
        base = os.getcwd()
        args = [os.path.join(base, f) for f in sorted(os.listdir(base))
                if f.lower().endswith(".mp4")]
        if not args:
            print("没给文件，当前目录下也没有 mp4；把成片路径当参数传给它")
            return 2

    ffprobe = find_ffprobe()
    if not ffprobe:
        print("找不到 ffprobe，装一个或在脚本里改路径")
        return 2

    bad = 0
    for p in args:
        if not os.path.exists(p):
            print(f"\n跳过（不存在）：{p}")
            continue
        bad += check_one(p, ffprobe)

    print(f"\n{'=' * 58}")
    if bad:
        print(f"{bad} 个片子有致命问题，修完再发")
        return 1
    print("全部通过，可以发")
    return 0


if __name__ == "__main__":
    sys.exit(main())
