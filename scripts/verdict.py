#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""统一验收：给一条成片打分，出 verdict.json（PASS / WARN / FAIL / NOT_MEASURED）。

借鉴 ffmpeg-skill 的「验证驱动」规矩：
  1. 每一行都必须真量（ffprobe / loudnorm / blackdetect 实测），不是我说好了；
  2. 量不到的项写 NOT_MEASURED，**不算通过**，并给补测办法；
  3. 每行都能追到：量到什么 → 对照什么 → 过没过 → 没过怎么修。

用法：
    python scripts/verdict.py 成片.mp4 --expect-duration 129.4 --size 1080x1920
    python scripts/verdict.py 成片.mp4 --config cfg_成片.json --content
    python scripts/verdict.py 成片.mp4 --expect-duration 129.4 --json

预期值从哪来：
    --expect-duration 秒   整片时长基准（不给就量不了 → 记 NOT_MEASURED）
    --config 配置.json     取里面的 duration；没有 duration 就仍要 --expect-duration
    --lufs -16 --lufs-tol 1.0   响度目标与容差
    --tp -1.0             真峰值上限（dBTP）
    --size 1080x1920      期望分辨率（只查偶数，不写也行）
    --fps 30              期望帧率（不写只查「恒定」）
    --content             追加黑帧/冻帧检查（更慢，大约再解码一遍）

产物：视频同目录的 <文件名>.verdict.json（或 --out 指定）；
退出码 0 = 通过（可带 WARN），1 = 有 FAIL 或 NOT_MEASURED。
"""
import argparse
import json
import os
import re
import shutil
import struct
import subprocess
import sys
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)

FFMPEG = ""
FFPROBE = ""
try:
    import _env
    FFMPEG = getattr(_env, "FFMPEG", "") or ""
    FFPROBE = getattr(_env, "FFPROBE", "") or ""
except Exception:
    pass
if not FFMPEG or not os.path.isfile(FFMPEG):
    FFMPEG = shutil.which("ffmpeg") or ""
if not FFPROBE or not os.path.isfile(FFPROBE):
    FFPROBE = shutil.which("ffprobe") or ""

PASS, WARN, FAIL, NM = "PASS", "WARN", "FAIL", "NOT_MEASURED"


def row(rid, name, expect, measured, status, basis="测量", fix=""):
    return {"id": rid, "name": name, "expect": expect, "measured": measured,
            "basis": basis, "status": status, "fix": fix}


# ---------- 测量 ----------
def probe(path):
    try:
        r = subprocess.run([FFPROBE, "-v", "error", "-print_format", "json",
                            "-show_format", "-show_streams", path],
                           capture_output=True, timeout=60)
        if r.returncode != 0:
            return None
        return json.loads(r.stdout.decode("utf-8", "replace"))
    except Exception:
        return None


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


def measure_loudness(path):
    """返回 (integrated_lufs, true_peak_dbtp) 或 (None, None)。"""
    try:
        r = subprocess.run([FFMPEG, "-hide_banner", "-nostats", "-i", path, "-vn", "-sn", "-dn",
                            "-af", "loudnorm=print_format=json", "-f", "null", "-"],
                           capture_output=True, timeout=900)
        txt = r.stderr.decode("utf-8", "replace")
        mi = re.search(r'"input_i"\s*:\s*"(-?[\d.]+|-inf)"', txt)
        mt = re.search(r'"input_tp"\s*:\s*"(-?[\d.]+|-inf)"', txt)
        f = lambda m: None if (not m or m.group(1) == "-inf") else float(m.group(1))
        return f(mi), f(mt)
    except Exception:
        return None, None


def detect_black_freeze(path):
    """返回 (黑帧区间[(start,end)], 冻帧起点[float])；测不了返回 None。"""
    try:
        r = subprocess.run([FFMPEG, "-hide_banner", "-nostats", "-i", path, "-an",
                            "-vf", "blackdetect=d=0.2:pix_th=0.10,freezedetect=n=-60dB:d=1.5",
                            "-f", "null", "-"], capture_output=True, timeout=1200)
        txt = r.stderr.decode("utf-8", "replace")
    except Exception:
        return None
    blacks = [(float(a), float(b)) for a, b in
              re.findall(r"black_start:([\d.]+)\s+black_end:([\d.]+)", txt)]
    freezes = [float(x) for x in re.findall(r"freeze_start:\s*([\d.]+)", txt)]
    if "Parsed_blackdetect" not in txt and "black_start" not in txt and "freezedetect" not in txt:
        return None
    return blacks, freezes


def fmt_t(t):
    t = int(round(t))
    return "%d:%02d" % (t // 60, t % 60)


# ---------- 判 ----------
def run(path, expect_dur=None, tol=0.5, lufs=-16.0, lufs_tol=1.0, tp=-1.0,
        size=None, fps=None, content=False):
    if not FFMPEG or not FFPROBE:
        return [row("env.ffmpeg", "ffmpeg / ffprobe", "两者可用", "找不到", FAIL,
                    basis="测量", fix="python scripts/doctor.py 看缺什么；再跑 setup_ffmpeg.py")]

    info = probe(path)
    if not info:
        return [row("probe.readable", "文件能读", "ffprobe 能解析出流信息", "读不出来", FAIL,
                    fix="文件可能没下完或已损坏，重新导出/重传")]
    streams = info.get("streams", [])
    vs = next((s for s in streams if s.get("codec_type") == "video"), None)
    a_s = next((s for s in streams if s.get("codec_type") == "audio"), None)
    fmt = info.get("format", {})
    dur = float(fmt.get("duration") or 0)

    rows = []
    if not vs or not a_s:
        rows.append(row("probe.streams", "视频流 + 音频流", "两条都在",
                        ("缺视频流" if not vs else "") + (" 缺音频流" if not a_s else ""), FAIL,
                        fix="口播成片必须有画面和人声；重导一遍并确认两条流"))
        return rows

    # 1) 容器 faststart
    kinds = [b[0] for b in top_boxes(path)]
    if "moov" not in kinds or "mdat" not in kinds:
        rows.append(row("container.faststart", "容器 faststart", "moov 在 mdat 前",
                        "缺 moov 或 mdat（文件不完整）", FAIL, fix="重新导出"))
    elif kinds.index("moov") < kinds.index("mdat"):
        rows.append(row("container.faststart", "容器 faststart", "moov 在 mdat 前", "moov 在前", PASS))
    else:
        rows.append(row("container.faststart", "容器 faststart", "moov 在 mdat 前", "moov 在后", FAIL,
                        fix="ffmpeg -i 原片.mp4 -c copy -movflags +faststart 修复.mp4"))

    # 2) 视频编码
    codec = vs.get("codec_name", "?")
    pix = vs.get("pix_fmt", "?")
    if codec == "h264" and pix == "yuv420p":
        rows.append(row("video.codec", "视频编码", "h264 / yuv420p", f"{codec} / {pix}", PASS))
    else:
        rows.append(row("video.codec", "视频编码", "h264 / yuv420p", f"{codec} / {pix}", FAIL,
                        fix="重编码：-c:v libx264 -pix_fmt yuv420p"))

    # 3) 分辨率
    w, h = int(vs.get("width") or 0), int(vs.get("height") or 0)
    if size:
        want = size.lower().replace("×", "x")
        ok = f"{w}x{h}" == want and w % 2 == 0 and h % 2 == 0
        rows.append(row("video.dims", "分辨率", want, f"{w}x{h}", PASS if ok else FAIL,
                        fix="检查导出参数 / 渲染设置"))
    else:
        ok = w > 0 and h > 0 and w % 2 == 0 and h % 2 == 0
        rows.append(row("video.dims", "分辨率（偶数边）", "宽高都是偶数", f"{w}x{h}", PASS if ok else FAIL,
                        fix="-vf scale=trunc(iw/2)*2:trunc(ih/2)*2"))

    # 4) 帧率
    def _fps(s):
        try:
            a, b = s.split("/")[:2]
            return float(a) / float(b) if float(b) else 0.0
        except Exception:
            return 0.0
    rf, af = _fps(vs.get("r_frame_rate", "")), _fps(vs.get("avg_frame_rate", ""))
    if abs(rf - af) > 0.05 or rf <= 0:
        rows.append(row("video.fps", "帧率恒定", "声明帧率 ≈ 平均帧率", f"{rf:.2f} / {af:.2f}", FAIL,
                        fix="-r 30 -fps_mode cfr 重导；VFR 源先转恒定帧率"))
    elif fps is not None and abs(rf - fps) > 0.1:
        rows.append(row("video.fps", "帧率", f"{fps:g} fps", f"{rf:.2f} fps", FAIL,
                        fix="按 --fps 重导或确认目标帧率"))
    else:
        rows.append(row("video.fps", "帧率恒定", f"{fps:g} fps" if fps else "声明 ≈ 平均", f"{rf:.2f} fps 恒定", PASS))

    # 5) 音频编码（口径同 publish_check：不稳吃只提醒）
    ac, sr, ch = a_s.get("codec_name", "?"), int(a_s.get("sample_rate") or 0), int(a_s.get("channels") or 0)
    if ac == "aac" and sr in (44100, 48000):
        rows.append(row("audio.format", "音频编码", "aac / 44.1 或 48 kHz", f"{ac} / {sr} Hz / {ch} 声道", PASS))
    else:
        rows.append(row("audio.format", "音频编码", "aac / 44.1 或 48 kHz", f"{ac} / {sr} Hz / {ch} 声道", WARN,
                        fix="-c:a aac -ar 48000 重封装"))

    # 6) 时长对基准
    if expect_dur is None:
        rows.append(row("duration.match", "时长对基准", "调用方给的 --expect-duration",
                        f"没给基准，实测 {dur:.2f}s", NM, basis="口径",
                        fix="补 --expect-duration <秒>（或 --config）后重跑；没有基准不算验收"))
    else:
        diff = dur - expect_dur
        rows.append(row("duration.match", "时长对基准", f"{expect_dur:.2f} ± {tol:g}s",
                        f"{dur:.2f}s（差 {diff:+.2f}s）", PASS if abs(diff) <= tol else FAIL,
                        basis="口径", fix="确认剪点/补录是否漏了一段；或改正基准"))

    # 7) 响度（实测）
    li, tp_m = measure_loudness(path)
    if li is None:
        rows.append(row("loudness.integrated", "整段响度", f"{lufs:g} ± {lufs_tol:g} LUFS",
                        "loudnorm 没量到", NM, fix="跑 python scripts/doctor.py 看 loudnorm 是否可用"))
    else:
        ok = abs(li - lufs) <= lufs_tol
        rows.append(row("loudness.integrated", "整段响度", f"{lufs:g} ± {lufs_tol:g} LUFS",
                        f"{li:.2f} LUFS", PASS if ok else FAIL, fix="重跑 denoise.py（归一到 -16 LUFS）"))
    if tp_m is None:
        rows.append(row("loudness.truepeak", "真峰值", f"≤ {tp:g} dBTP", "没量到", NM,
                        fix="同上一行"))
    else:
        rows.append(row("loudness.truepeak", "真峰值", f"≤ {tp:g} dBTP", f"{tp_m:.2f} dBTP",
                        PASS if tp_m <= tp + 1e-6 else FAIL, fix="限幅：-af alimiter=limit=0.89 或降 1 dB 重导"))

    # 8) 可选：黑帧 / 冻帧
    if content:
        got = detect_black_freeze(path)
        if got is None:
            rows.append(row("content.black", "黑帧检查", "blackdetect 可跑", "测不了", NM,
                            fix="ffmpeg 缺 blackdetect/freezedetect，换完整构建；或去掉 --content"))
        else:
            blacks, freezes = got
            if blacks:
                rows.append(row("content.black", "黑帧检查", "无 ≥0.2s 的纯黑段",
                                "; ".join(f"{fmt_t(a)}–{fmt_t(b)}" for a, b in blacks[:5]), WARN,
                                fix="如果是设计内的转场黑场可忽略；否则回查导出/拼接"))
            else:
                rows.append(row("content.black", "黑帧检查", "无 ≥0.2s 的纯黑段", "0 段", PASS))
            if freezes:
                rows.append(row("content.freeze", "冻帧检查", "无 ≥1.5s 的完全静止段",
                                ", ".join(fmt_t(x) for x in freezes[:6]), WARN,
                                fix="看是不是画面设计（静态卡）；不是就回查渲染是否卡住"))
            else:
                rows.append(row("content.freeze", "冻帧检查", "无 ≥1.5s 的完全静止段", "0 段", PASS))

    return rows


def main():
    ap = argparse.ArgumentParser(description="统一验收 → verdict.json")
    ap.add_argument("video")
    ap.add_argument("--expect-duration", type=float, default=None, help="整片时长基准（秒）")
    ap.add_argument("--config", help="成片配置 json（取 duration）")
    ap.add_argument("--tol", type=float, default=0.5, help="时长容差（秒），默认 0.5")
    ap.add_argument("--lufs", type=float, default=-16.0)
    ap.add_argument("--lufs-tol", type=float, default=1.0)
    ap.add_argument("--tp", type=float, default=-1.0)
    ap.add_argument("--size", help="期望分辨率，例 1080x1920")
    ap.add_argument("--fps", type=float, default=None)
    ap.add_argument("--content", action="store_true", help="追加黑帧/冻帧检查")
    ap.add_argument("--out", help="verdict.json 输出路径")
    ap.add_argument("--json", action="store_true", help="只输出 JSON")
    a = ap.parse_args()

    if not os.path.isfile(a.video):
        print("找不到视频：" + a.video)
        return 2
    expect = a.expect_duration
    if expect is None and a.config and os.path.isfile(a.config):
        try:
            cfg = json.load(open(a.config, encoding="utf-8"))
            if cfg.get("duration") is not None:
                expect = float(cfg["duration"])
        except Exception:
            pass

    rows = run(a.video, expect_dur=expect, tol=a.tol, lufs=a.lufs, lufs_tol=a.lufs_tol,
               tp=a.tp, size=a.size, fps=a.fps, content=a.content)
    cnt = {k: sum(1 for r in rows if r["status"] == k) for k in (PASS, WARN, FAIL, NM)}
    ok = cnt[FAIL] == 0 and cnt[NM] == 0
    result = {
        "file": os.path.abspath(a.video),
        "size_mb": round(os.path.getsize(a.video) / 1048576.0, 2),
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "ok": ok,
        "verdict": "通过" if ok else "不通过",
        "summary": cnt,
        "rows": rows,
    }
    out = a.out or os.path.splitext(a.video)[0] + ".verdict.json"
    with open(out, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)

    if a.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if ok else 1

    print("验收 · %s（%.1f MB）" % (os.path.basename(a.video), result["size_mb"]))
    for i, r in enumerate(rows, 1):
        print("  %-12s %-2d %-22s 量: %-28s 期: %s" % (r["status"], i, r["name"], r["measured"], r["expect"]))
        if r["status"] in (FAIL, NM) and r["fix"]:
            print("                    修: " + r["fix"])
    print()
    print("  PASS %d · WARN %d · FAIL %d · NOT_MEASURED %d" % (cnt[PASS], cnt[WARN], cnt[FAIL], cnt[NM]))
    print("  结论: %s" % ("通过" if ok else "不通过（FAIL 或 NOT_MEASURED 都算不过）"))
    print("  verdict.json -> " + out)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
