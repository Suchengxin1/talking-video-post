# -*- coding: utf-8 -*-
r"""
一键剪停顿：自动去掉口播里的空档和多余换气间隙

原理：把音轨切成一帧 25ms 的窗口算音量，低于人声阈值的地方判为静音。
静音段超过 min-sil（默认 0.45 秒）就把中间剪掉，只留 pad（默认 0.15 秒）的呼吸感，
避免剪成连珠炮。短于 0.45 秒的停顿一律不动，保住说话节奏。

用法：
    python cut_silence.py                   处理 video-in\ 里的全部视频
    python cut_silence.py 路径\到\某个.mp4   只处理这一个
    python cut_silence.py --min-sil 0.6     更保守，只剪长停顿
    python cut_silence.py --pad 0.25        每段停顿留得更多
    python cut_silence.py --speed 1.2       顺手变速 1.2 倍（保音调）
    python cut_silence.py --dry             只报告能剪掉多少秒，不出片

注意顺序：先剪停顿、后变速。反过来的话停顿已经被压缩 1.2 倍，
原本 0.54 秒的空档只剩 0.45 秒，会漏检。

输出：video-out\<原名>-剪停顿.mp4，以及每段剪掉的明细。
视频需要重编码（剪点不连续，无法流复制），用 CRF 18 视觉无损。
"""

import os
import subprocess
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)

import _env

_env.require()
import numpy as np

FFMPEG, FFPROBE = _env.FFMPEG, _env.FFPROBE
IN_DIR, OUT_DIR = _env.IN_DIR, _env.OUT_DIR
VIDEO_EXT = {".mp4", ".mov", ".m4v", ".mkv", ".avi", ".flv", ".ts", ".webm"}

SR = 16000
WIN = 0.025
HOP = 0.010

MIN_SIL = 0.45     # 多长的空档才剪
PAD = 0.15         # 每段空档两端各留多少
MIN_KEEP = 0.35    # 剪完剩下的碎片短于这个就并掉
EDGE = 0.12        # 语音边界外扩，保护字头字尾


def say(msg=""):
    print(msg, flush=True)


def decode(path):
    r = subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-i", path,
                        "-vn", "-ac", "1", "-ar", str(SR), "-f", "f32le", "-"],
                       capture_output=True)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.decode("utf-8", "replace")[-400:])
    return np.frombuffer(r.stdout, dtype=np.float32)


def duration(path):
    r = subprocess.run([FFPROBE, "-v", "error", "-show_entries", "format=duration",
                        "-of", "csv=p=0", path], capture_output=True, text=True)
    try:
        return float(r.stdout.strip())
    except ValueError:
        return 0.0


def speech_mask(a):
    win = int(SR * WIN)
    hop = int(SR * HOP)
    n = 1 + max(0, (a.size - win) // hop)
    idx = np.arange(win)[None, :] + hop * np.arange(n)[:, None]
    frames = a[idx].astype(np.float64)
    db = 20 * np.log10(np.sqrt(np.mean(frames ** 2, axis=1)) + 1e-12)
    p10, p95 = float(np.percentile(db, 10)), float(np.percentile(db, 95))
    thr = max(p95 - 25.0, p10 + 10.0)
    mask = db > thr
    # 用 ±EDGE 的窗口做「有语音」的膨胀，防止切到字头字尾的弱音
    pad = int(EDGE / HOP)
    if pad > 0:
        k = np.ones(2 * pad + 1)
        mask = np.convolve(mask.astype(float), k, mode="same") > 0
    return mask, thr


def plan(a, dur, min_sil, pad, head=0.0):
    mask, thr = speech_mask(a)
    hop_s = HOP
    segs = []
    i, n = 0, len(mask)
    while i < n:
        if not mask[i]:
            j = i
            while j < n and not mask[j]:
                j += 1
            s, e = i * hop_s, min(j * hop_s, dur)
            if e - s >= min_sil:
                segs.append([s, e])
            i = j
        else:
            i += 1

    # 开头 head 秒内不做任何删减：留出挑封面的余量
    if head > 0:
        segs = [x for x in segs if x[0] >= head - 1e-6]

    # 计算保留区间
    keep = []
    cur = 0.0
    for s, e in segs:
        cut_s = s + pad
        cut_e = e - pad
        if cut_e - cut_s < 0.05:
            continue
        if cut_s - cur > MIN_KEEP:
            keep.append((cur, cut_s))
            cur = cut_e
        else:
            continue
    if dur - cur > 0.05:
        keep.append((cur, dur))
    return keep, segs, thr


def build_filter(keep, speed=1.0):
    parts = []
    for i, (s, e) in enumerate(keep):
        parts.append(f"[0:v]trim=start={s:.3f}:end={e:.3f},setpts=PTS-STARTPTS[v{i}]")
        parts.append(f"[0:a]atrim=start={s:.3f}:end={e:.3f},asetpts=PTS-STARTPTS[a{i}]")
    cat = "".join(f"[v{i}][a{i}]" for i in range(len(keep)))
    parts.append(f"{cat}concat=n={len(keep)}:v=1:a=1[cv][ca]")
    if abs(speed - 1.0) > 1e-3:
        # 画面 setpts 压缩、声音 atempo 变速：atempo 保音调，不会变尖
        sp = f"{speed:.4f}"
        parts.append(f"[cv]setpts=PTS/{sp}[vo]")
        parts.append(f"[ca]atempo={sp}[ao]")
    else:
        parts.append("[cv]null[vo]")
        parts.append("[ca]anull[ao]")
    return ";\n".join(parts)


def process(src, min_sil, pad, dry=False, with_denoise=False, speed=1.0, crf=18, head=0.0, fft_extra=0):
    name = os.path.splitext(os.path.basename(src))[0]
    dur = duration(src)
    try:
        a = decode(src)
    except RuntimeError as ex:
        say(f"  [跳过] {os.path.basename(src)}：{ex}")
        return False

    keep, segs, thr = plan(a, dur, min_sil, pad, head)
    cut = sum(e - s for s, e in segs) - sum(min(pad * 2, e - s) for s, e in segs)
    new_dur = sum(e - s for s, e in keep)
    say(f"  {os.path.basename(src)}：{dur:.1f}s，检出 {len(segs)} 段空档（阈值 {thr:.0f}dB）"
        f"，剪掉约 {dur - new_dur:.1f}s → {new_dur:.1f}s"
        + (f"，变速 {speed:g}x 后成片 {new_dur / speed:.1f}s" if abs(speed - 1) > 1e-3 else ""))
    for s, e in segs[:12]:
        say(f"     空档 {s:.2f}-{e:.2f}s（{e - s:.2f}s）")
    if len(segs) > 12:
        say(f"     …另 {len(segs) - 12} 段")

    if dry or not keep:
        return True

    dst = os.path.join(OUT_DIR, name + "-剪停顿.mp4")
    os.makedirs(OUT_DIR, exist_ok=True)
    graph = build_filter(keep, speed)

    r = subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-i", src,
                        "-filter_complex", graph,
                        "-map", "[vo]", "-map", "[ao]",
                        "-c:v", "libx264", "-preset", "veryfast", "-crf", str(crf),
                        "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k",
                        "-movflags", "+faststart", dst],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        say("  [失败] " + (r.stderr.strip()[-600:] or f"退出码 {r.returncode}"))
        return False
    say(f"  完成：{os.path.basename(dst)}（{os.path.getsize(dst) / 1048576:.1f} MB，"
        f"{duration(dst):.1f}s）")

    if with_denoise:
        try:
            import denoise as D
            say("  接着降噪…")
            if D.process(dst, extra_fft=fft_extra):
                try:
                    os.remove(dst)   # 中间件删掉，只留 -剪停顿-降噪
                except OSError:
                    pass
        except Exception as ex:
            say(f"  [降噪失败] {ex}")
    return True


def main():
    args = list(sys.argv[1:])
    min_sil, pad, speed, crf, head, fft_extra = MIN_SIL, PAD, 1.0, 18, 0.0, 0
    dry = "--dry" in args
    with_denoise = "--with-denoise" in args
    args = [a for a in args if a not in ("--dry", "--with-denoise")]
    for flag in ("--min-sil", "--pad", "--speed", "--crf", "--keep-head", "--fft-extra"):
        if flag in args:
            i = args.index(flag)
            try:
                v = float(args[i + 1])
                if flag == "--min-sil":
                    min_sil = v
                elif flag == "--speed":
                    speed = v
                elif flag == "--crf":
                    crf = int(v)
                elif flag == "--keep-head":
                    head = v
                elif flag == "--fft-extra":
                    fft_extra = v
                else:
                    pad = v
                del args[i:i + 2]
            except (IndexError, ValueError):
                pass

    if not os.path.isfile(FFMPEG):
        say(f"[错误] 找不到 ffmpeg：{FFMPEG}")
        return 1
    os.makedirs(IN_DIR, exist_ok=True)
    os.makedirs(OUT_DIR, exist_ok=True)

    if args:
        files = [a for a in args if os.path.isfile(a)]
        for m in [a for a in args if not os.path.isfile(a)]:
            say(f"[错误] 找不到文件：{m}")
    else:
        files = [os.path.join(IN_DIR, n) for n in sorted(os.listdir(IN_DIR))
                 if os.path.splitext(n)[1].lower() in VIDEO_EXT]

    if not files:
        say(f"video-in 里没有视频。把文件放进：{IN_DIR}")
        return 1

    say(f"共 {len(files)} 个文件，空档阈值 {min_sil}s / 两端留 {pad}s")
    ok = sum(1 for f in files if process(f, min_sil, pad, dry, with_denoise, speed, crf, head, fft_extra))
    say(f"\n完成 {ok}/{len(files)}")
    return 0 if ok == len(files) else 2


if __name__ == "__main__":
    sys.exit(main())
