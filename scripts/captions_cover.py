#!/usr/bin/env python3
# -*- coding: utf-8 -*-
r"""一条命令给口播成片加「抖音风格字幕」+「统一封面」。

    python scripts/captions_cover.py "成片.mp4" --day 62 --title "知识库到底该放什么" --time 45

它会：
  1. 找不到字幕稿时先转写（离线 SenseVoice，不联网）
  2. 出 ASS（有断句稿就照断句稿，没有就自动切句——自动切句会偶尔切在词中间）
  3. 烧字幕 → `<名>-字幕版.mp4`（重编码视频，音频直通，moov 前置）
  4. 抽帧出封面 → `<名>-封面.jpg`（1080×1440，左上 Day N + 黄标题）
  5. 跑 publish_check，把指标打出来

判据（脚本会自己检查并打警告）：
  · 每行 ≤10 字，超了贴边甚至出画
  · 字幕底边 85.5% 屏高，不出画、不压脸
  · 成片 moov 在前 / h264 / yuv420p / 响度 -16±1 LUFS
  · 封面 1080×1440，标题每行 ≤9 字，<500KB
"""
import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL_ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)

try:
    import _env as _E
    FF, FFPROBE = _E.FFMPEG, _E.FFPROBE
except Exception:
    FF = FFPROBE = ""

FONT_DIRS = [
    os.path.join(SKILL_ROOT, "vendor", "fonts"),
]
TRANSCRIBE = [
    os.environ.get("TVP_TRANSCRIBE", ""),
    os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
             "转写", "transcribe.py"),
]
TRANSCRIBE_PY = [
    os.environ.get("TVP_TRANSCRIBE_PY", ""),
    os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
             "vendor", "transcribe", "venv", "Scripts", "python.exe"),
]


def log(m):
    print(m, file=sys.stderr, flush=True)


def first_file(paths):
    for p in paths:
        if p and os.path.isfile(p):
            return p
    return ""


def first_dir(paths):
    for p in paths:
        if p and os.path.isdir(p):
            return p
    return ""


def esc(p):
    """ffmpeg filter 里的 Windows 路径：反斜杠转正斜杠，冒号要转义。"""
    return p.replace("\\", "/").replace(":", r"\:")


def run(cmd, **kw):
    log("  $ " + " ".join(cmd[:4]) + (" …" if len(cmd) > 4 else ""))
    return subprocess.run(cmd, **kw)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("video")
    ap.add_argument("--srt", help="现成的转写稿；不给就在视频同目录找同名 .srt")
    ap.add_argument("--seg", help="人工断句稿（一行一条，| 换行，**词** 标黄）")
    ap.add_argument("--day", default="", help="封面左上角 Day 编号，默认不留")
    ap.add_argument("--title", default="", help="封面标题（正式发之前先问用户）；不给就不出封面")
    ap.add_argument("--time", type=float, default=1.0, help="封面抽第几秒的帧；默认从原片前5秒选，需配合 --cover-source")
    ap.add_argument("--cover-source", default="", help="封面抽帧来源（通常传未剪辑原片）；不传则用当前成片")
    ap.add_argument("--font-scale", type=float, default=1.0,
                    help="字幕字号缩放；0.85=小一圈（用户 2026-12-12 偏好）")
    ap.add_argument("--per-line", action="store_true",
                    help="字幕逐行出现（第1行说到才出、第2行说到才出，同页一起收）；不传=每页整页同时出现")
    ap.add_argument("--outdir", help="产物目录，默认和视频同目录")
    ap.add_argument("--transcribe", action="store_true", help="强制重跑转写")
    ap.add_argument("--no-burn", action="store_true", help="只出封面，不烧字幕")
    ap.add_argument("--dry", action="store_true", help="只打印将要执行的命令")
    a = ap.parse_args()

    video = os.path.abspath(a.video)
    if not os.path.isfile(video):
        sys.exit(f"找不到视频：{video}")
    if not FF:
        sys.exit("[缺少 ffmpeg] 运行一次： python scripts/setup_ffmpeg.py")

    stem = os.path.splitext(os.path.basename(video))[0]
    outdir = os.path.abspath(a.outdir or os.path.dirname(video))
    os.makedirs(outdir, exist_ok=True)
    work = tempfile.mkdtemp(prefix="cap_")

    # 1) 字幕稿
    srt = os.path.abspath(a.srt) if a.srt else os.path.join(os.path.dirname(video), stem + ".srt")
    if a.transcribe or not os.path.isfile(srt):
        tp = first_file(TRANSCRIBE)
        if not tp:
            sys.exit("没找到转写脚本（离线转写/transcribe.py）；要么给 --srt，要么设 TVP_TRANSCRIBE")
        py = first_file(TRANSCRIBE_PY) or sys.executable
        log(f"[1/5] 转写（离线 SenseVoice）→ {os.path.dirname(srt)}")
        if not a.dry:
            run([py, tp, video, "--out", os.path.dirname(srt)], check=True)
        if not os.path.isfile(srt):
            sys.exit(f"转写没产出 {srt}")
    else:
        log(f"[1/5] 用现成转写稿：{srt}")

    # 2) ASS：优先显式 --seg，其次自动找同目录的断句稿。
    # 断句稿里的 **词** 是关键词标黄的唯一来源；漏传会变成全白字幕。
    ass = os.path.join(work, stem + ".ass")
    cmd = [sys.executable, os.path.join(HERE, "make_ass.py"), srt, "--out", ass, "--video", video]
    if a.font_scale != 1.0:
        cmd += ["--font-scale", str(a.font_scale)]
    if getattr(a, "per_line", False):
        cmd += ["--per-line"]
    seg = os.path.abspath(a.seg) if a.seg else ""
    if not seg:
        for name in (stem + "-断句稿.txt", stem + "_断句稿.txt", stem + ".断句.txt"):
            candidate = os.path.join(os.path.dirname(video), name)
            if os.path.isfile(candidate):
                seg = os.path.abspath(candidate)
                break
    if seg:
        if not os.path.isfile(seg):
            sys.exit(f"找不到断句稿：{seg}")
        with open(seg, encoding="utf-8-sig") as fh:
            highlight_count = fh.read().count("**") // 2
        cmd += ["--script", seg]
        log(f"     用断句稿：{seg}（识别到 {highlight_count} 处关键词标黄）")
        if highlight_count == 0:
            log("     警告：断句稿里没有 **关键词** 标记，本次字幕不会标黄")
    else:
        log("     没给 --seg，同目录也没找到断句稿，走全自动切句；正式发应补 **关键词** 断句稿")
    log("[2/5] 排 ASS")
    if not a.dry:
        env = dict(os.environ, PYTHONIOENCODING="utf-8")
        r = subprocess.run(cmd, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", env=env)
        if r.returncode != 0:
            sys.exit("make_ass 失败：\n" + (r.stderr or "")[-800:])
        warn = [l for l in (r.stderr or "").splitlines() if l.startswith("警告")]
        for w in warn:
            log("     " + w)
        if not os.path.isfile(ass):
            sys.exit("没生成 ass")

    fontdir = first_dir(FONT_DIRS)
    if not fontdir:
        sys.exit("找不到字体目录（应在 vendor/fonts）")

    # 3) 烧字幕
    out_mp4 = os.path.join(outdir, stem + "-字幕版.mp4")
    if a.no_burn:
        log("[3/5] 跳过烧字幕（--no-burn）")
    else:
        vf = f"subtitles=filename='{esc(ass)}':fontsdir='{esc(fontdir)}'"
        burn = [FF, "-y", "-hide_banner", "-loglevel", "error", "-i", video, "-vf", vf,
                "-c:v", "libx264", "-crf", "18", "-preset", "medium",
                "-pix_fmt", "yuv420p", "-c:a", "copy", "-movflags", "+faststart", out_mp4]
        log(f"[3/5] 烧字幕 → {out_mp4}")
        if not a.dry:
            run(burn, check=True)
            if not os.path.isfile(out_mp4):
                sys.exit("烧完没出文件")

    # 4) 封面
    out_jpg = os.path.join(outdir, stem + "-封面.jpg")
    if not a.title:
        log("[4/5] 没给 --title，跳过封面（正式发之前先问用户标题）")
    else:
        log(f"[4/5] 出封面 → {out_jpg}")
        cover_video = os.path.abspath(a.cover_source) if a.cover_source else video
        if not os.path.isfile(cover_video):
            sys.exit(f"找不到封面来源视频：{cover_video}")
        c = [sys.executable, os.path.join(HERE, "make_cover.py"), cover_video,
             "--time", str(a.time), "--out", out_jpg, "--title", a.title]
        if a.day:
            c += ["--day", str(a.day)]
        if not a.dry:
            run(c, check=True)

    # 5) 验收
    log("[5/5] 验收")
    if a.dry:
        return
    pc = os.path.join(HERE, "publish_check.py")
    if os.path.isfile(pc) and os.path.isfile(out_mp4):
        subprocess.run([sys.executable, pc, out_mp4])
    for f in (out_mp4, out_jpg):
        if os.path.isfile(f):
            log(f"     {f}  {os.path.getsize(f) / 1048576:.1f}MB")

    shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    main()
