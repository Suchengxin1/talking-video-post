# -*- coding: utf-8 -*-
"""按秒数保留区间剪一条片子（删掉区间外的内容）。

用法：
    python cut_ranges.py 源文件 "0-37.2,39.73-56.35,76.3-84.05,85.45-87.45,91.1-94.7" 输出.mp4 [--speed 1.1]

说明：区间是源片时间轴上的秒数，按顺序拼接；视频跟着一起剪，不做流复制（必须重编码）。
"""

import argparse
import os
import subprocess
import sys

import _env

_env.require()
FF = _env.FFMPEG


def parse_ranges(text):
    out = []
    for part in text.split(","):
        part = part.strip()
        if not part:
            continue
        a, b = part.split("-")
        a, b = float(a), float(b)
        if b <= a:
            raise ValueError(f"区间不对：{part}")
        out.append((a, b))
    return out


def build_filter(ranges, speed):
    parts = []
    for i, (a, b) in enumerate(ranges):
        parts.append(f"[0:v]trim={a}:{b},setpts=PTS-STARTPTS[v{i}]")
        parts.append(f"[0:a]atrim={a}:{b},asetpts=PTS-STARTPTS[a{i}]")
    vv = "".join(f"[v{i}]" for i in range(len(ranges)))
    aa = "".join(f"[a{i}]" for i in range(len(ranges)))
    parts.append(f"{vv}concat=n={len(ranges)}:v=1:a=0[vc]")
    parts.append(f"{aa}concat=n={len(ranges)}:v=0:a=1[ac]")
    tail_v = "vc"
    tail_a = "ac"
    if abs(speed - 1.0) > 1e-6:
        parts.append(f"[vc]setpts=PTS/{speed}[vs]")
        parts.append(f"[ac]atempo={speed}[as]")
        tail_v, tail_a = "vs", "as"
    return ";".join(parts), tail_v, tail_a


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("src")
    ap.add_argument("ranges")
    ap.add_argument("out")
    ap.add_argument("--speed", type=float, default=1.0)
    ap.add_argument("--crf", type=int, default=20)
    ap.add_argument("--no-loudnorm", action="store_true")
    a = ap.parse_args()

    ranges = parse_ranges(a.ranges)
    f, tv, ta = build_filter(ranges, a.speed)
    if not a.no_loudnorm:
        f += f";[{ta}]loudnorm=I=-16:TP=-1.5:LRA=11[aout]"
        ta = "aout"

    cmd = [FF, "-y", "-v", "warning", "-stats", "-i", a.src,
           "-filter_complex", f,
           "-map", f"[{tv}]", "-map", f"[{ta}]",
           "-c:v", "libx264", "-crf", str(a.crf), "-preset", "medium",
           "-pix_fmt", "yuv420p", "-c:a", "aac", "-ar", "48000", "-b:a", "192k",
           "-movflags", "+faststart", a.out]
    print(f"保留 {len(ranges)} 段，共 {sum(b - a for a, b in ranges):.2f}s，变速 x{a.speed}")
    r = subprocess.run(cmd)
    if r.returncode != 0:
        print("[失败] ffmpeg 返回", r.returncode)
        return 1
    print("输出：", a.out, f"{os.path.getsize(a.out) / 1048576:.1f} MB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
