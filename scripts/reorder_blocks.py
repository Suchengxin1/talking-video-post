# -*- coding: utf-8 -*-
"""句块重排：把一段平铺直叙的口播按「整句」搬家，换整体结构（结果前置 / 预告前置 / CTA 收尾）。

不改一个字、不重拍：把原片按断句稿逐句切成块，块与块之间是静音缝（VAD 边界），
你给一个「块的新顺序」，按新顺序整块拼接，总时长不变。
同时输出：接缝跳跃度报表（量化画面跳不跳）+ 接缝对照图（眼睛看）+ 新顺序的 SRT（字幕重算用）。

输入：
    原片（转写前的原始口播 mp4）
    断句稿 .srt（离线转写 transcribe.py 产出的逐句时间码）

用法：
    # 1) 先看句块表（带「可搬度」自动提示）
    python reorder_blocks.py 原片.mp4 --srt 原片.srt --table

    # 2) 按新顺序出片：--order 写块号，a-b 表示把 a 到 b 这几块当成一句（连着的）一起搬
    #    口播默认 --pin 1：第 1 句（标题/系列身份句）钉在最前不动，关键结果放它后面（第 2 句起）
    python reorder_blocks.py 原片.mp4 --srt 原片.srt --order "1,7-9,2-6,10-20" --pin 1 --out 重排.mp4

顺序必须是 1..N 每个块号恰好用一次。块号来自 --table。

接缝跳跃度怎么读（--report-dir 会给 seams.csv + seams.jpg）：
    base    = 原片本来就相邻的两句之间的帧差（正常语流接缝长什么样）
    base    = 原片自然句缝的帧差中位数（只是参考：自然句缝两帧只差口型，任何真剪接都会是它的好几倍）
    档位按绝对帧差（灰度 0–255，均值绝对差）+ 变动面积（像素差 >20 的占比）分：
    帧差 <= 8 且 变动面积 < 0.12  → 轻微：直接接
    帧差 <= 16 且 变动面积 < 0.25 → 中等：能接，想更稳盖 0.3 秒卡
    帧差 > 16 或 变动面积 >= 0.25 → 明显：接缝处盖 0.3–0.6 秒章节卡/字幕卡/B-roll，或别搬这一处
    帧差大只说明"人动了"，不一定难看（同一个机位同一张椅子上的跳切观众很习惯）；最终以 seams.jpg 肉眼为准。
"""

import argparse
import csv
import os
import re
import subprocess
import sys

import _env

_env.require()
FF = _env.FFMPEG
FP = _env.FFPROBE

# ---------- 解析 ----------

def parse_srt(path):
    with open(path, "r", encoding="utf-8-sig", errors="replace") as f:
        raw = f.read().replace("\r\n", "\n")
    blocks = []
    for chunk in re.split(r"\n\s*\n", raw.strip()):
        lines = [x for x in chunk.split("\n") if x.strip()]
        if len(lines) < 2:
            continue
        m = re.search(r"(\d+:\d+:\d+[,.]\d+)\s*-->\s*(\d+:\d+:\d+[,.]\d+)", chunk)
        if not m:
            continue
        a = to_sec(m.group(1))
        b = to_sec(m.group(2))
        text = "".join(lines[2:]) if lines[0].strip().isdigit() else "".join(lines[1:])
        blocks.append({"in0": a, "out0": b, "text": text.strip()})
    blocks.sort(key=lambda x: x["in0"])
    return blocks


def to_sec(s):
    s = s.replace(",", ".")
    h, m, x = s.split(":")
    return int(h) * 3600 + int(m) * 60 + float(x)


def fmt_srt_t(t):
    t = max(0.0, t)
    ms = int(round(t * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def probe_dur(path):
    r = subprocess.run([FP, "-v", "error", "-show_entries", "format=duration",
                        "-of", "default=nw=1:nk=1", path], capture_output=True, text=True)
    return float(r.stdout.strip())


def build_blocks(srts, dur, preroll):
    """把逐句时间码变成首尾相接、无重叠的块：边界落在两句之间的静音缝里。"""
    n = len(srts)
    bnd = [0.0]  # bnd[i] = 块 i+1 的入点；bnd[0]=0
    for i in range(1, n):
        s = srts[i]["in0"]
        prev_end = srts[i - 1]["out0"]
        # 前一句结束到这一句开始之间是静音缝，边界取在缝里（偏向本句入点前 preroll 秒）
        cut = max(prev_end, s - preroll) if s - preroll > prev_end else (prev_end + s) / 2.0
        cut = min(cut, s)               # 不越过本句起点
        cut = max(cut, bnd[-1] + 0.05)  # 至少给上一块留 50ms
        bnd.append(round(cut, 3))
    bnd.append(round(dur, 3))
    blocks = []
    for i in range(n):
        blocks.append({"id": i + 1, "a": bnd[i], "b": bnd[i + 1],
                       "text": srts[i]["text"], "src_in": srts[i]["in0"], "src_out": srts[i]["out0"]})
    return blocks


# 可搬度提示（自动、只提示不阻止）：只看字面
_ORD = re.compile(r"(首先|然后|其次|接着|接下来|下面|第一步|第二步|第一站|第二站|第一|第二|第三|第四|第五|最后|刚才|前面|刚刚)")
_DEIX = re.compile(r"(这个|那个|这里|这儿|这样|那样|以上|上面|上述|刚才说的|前面说的)")
_NEXT = re.compile(r"(下一条|下期|下一篇|下集|明天|后面我会|另外开一条|关注|收藏|合集)")
_COST = re.compile(r"(不设|不开|否则|不然|白跑|白干|重来|会睡|休眠|封号|花十几|几百|成本|亏)")


def hints(text):
    h = []
    if _ORD.search(text):
        h.append("含序数/承接")
    if _DEIX.search(text):
        h.append("含指代")
    if _NEXT.search(text):
        h.append("预告/CTA候选")
    if _COST.search(text):
        h.append("代价候选")
    return h


def write_table(blocks, path):
    lines = ["| 块 | 原片起 | 原片止 | 时长 | 自动提示 | 台词 |", "|---:|---:|---:|---:|---|---|"]
    for b in blocks:
        lines.append(f"| {b['id']} | {b['a']:.2f} | {b['b']:.2f} | {b['b'] - b['a']:.2f} | "
                     f"{'、'.join(hints(b['text'])) or ''} | {b['text']} |")
    txt = "\n".join(lines)
    if path:
        with open(path, "w", encoding="utf-8") as f:
            f.write(txt + "\n")
    return txt


# ---------- 顺序 ----------

def parse_order(order, n):
    toks = [x.strip() for x in re.split(r"[,\s]+", order.strip()) if x.strip()]
    seq = []
    for tk in toks:
        if "-" in tk:
            a, b = tk.split("-")
            a, b = int(a), int(b)
            if b < a:
                raise ValueError(f"区间倒置：{tk}")
            seq.extend(range(a, b + 1))
        else:
            seq.append(int(tk))
    if sorted(seq) != list(range(1, n + 1)):
        miss = sorted(set(range(1, n + 1)) - set(seq))
        dup = sorted({x for x in seq if seq.count(x) > 1})
        raise ValueError(f"顺序必须 1..{n} 每块恰好一次；缺 {miss} 重 {dup}")
    return seq


def to_segments(seq, blocks, n):
    """相邻且在原片里也连续的块合并成一段（少一个接缝）。"""
    segs = []
    for x in seq:
        if segs and x == segs[-1][1] + 1:
            segs[-1][1] = x
        else:
            segs.append([x, x])
    return [(blocks[a - 1]["a"], blocks[b - 1]["b"], a, b) for a, b in segs]


# ---------- 渲染 ----------

def render(src, segs, out, crf=20, fade_ms=10, loudnorm=True):
    parts = []
    fade = fade_ms / 1000.0
    for i, (a, b, _, _) in enumerate(segs):
        d = b - a
        parts.append(f"[0:v]trim=start={a:.3f}:end={b:.3f},setpts=PTS-STARTPTS[v{i}]")
        af = (f"[0:a]atrim=start={a:.3f}:end={b:.3f},asetpts=PTS-STARTPTS,"
              f"afade=t=in:st=0:d={fade:.3f},afade=t=out:st={max(0.0, d - fade):.3f}:d={fade:.3f}[a{i}]")
        parts.append(af)
    vv = "".join(f"[v{i}]" for i in range(len(segs)))
    aa = "".join(f"[a{i}]" for i in range(len(segs)))
    parts.append(f"{vv}concat=n={len(segs)}:v=1:a=0[vc]")
    parts.append(f"{aa}concat=n={len(segs)}:v=0:a=1[ac]")
    ta = "ac"
    if loudnorm:
        parts.append("[ac]loudnorm=I=-16:TP=-1.5:LRA=11[aout]")
        ta = "aout"
    f = ";".join(parts)
    cmd = [FF, "-y", "-v", "error", "-nostats", "-i", src, "-filter_complex", f,
           "-map", "[vc]", "-map", f"[{ta}]",
           "-c:v", "libx264", "-crf", str(crf), "-preset", "medium", "-pix_fmt", "yuv420p",
           "-c:a", "aac", "-ar", "48000", "-b:a", "192k", "-movflags", "+faststart", out]
    r = subprocess.run(cmd)
    return r.returncode == 0


# ---------- 接缝跳跃度 ----------

GW, GH = 84, 150


def gray_frame(src, t):
    import numpy as np
    buf = b""
    for k in range(5):  # 末帧可能比音频短几十毫秒，取不到就往前退一点
        cmd = [FF, "-v", "error", "-ss", f"{max(0.0, t - 0.08 * k):.3f}", "-i", src, "-frames:v", "1",
               "-vf", f"scale={GW}:{GH}", "-pix_fmt", "rgb24", "-f", "rawvideo", "-"]
        buf = subprocess.run(cmd, capture_output=True).stdout
        if len(buf) >= GW * GH * 3:
            break
    if len(buf) < GW * GH * 3:
        return None
    a = np.frombuffer(buf[:GW * GH * 3], dtype="uint8").reshape(GH, GW, 3).astype("float32")
    return a[..., 0] * 0.299 + a[..., 1] * 0.587 + a[..., 2] * 0.114


def seam_diff(src, ta, tb):
    import numpy as np
    A = gray_frame(src, ta)
    B = gray_frame(src, tb)
    if A is None or B is None:
        return None, None
    d = np.abs(A - B)
    return float(d.mean()), float((d > 20).mean())


def pct(vals, p):
    s = sorted(vals)
    if not s:
        return float("nan")
    k = min(len(s) - 1, max(0, int(round((len(s) - 1) * p))))
    return s[k]


def seam_report(src, blocks, segs, out_dir, sheet=True):
    os.makedirs(out_dir, exist_ok=True)
    dur = blocks[-1]["b"]

    def _clamp(t):
        return max(0.0, min(t, dur - 0.07))

    # 基准：原片本来相邻的句缝
    base = []
    for i in range(len(blocks) - 1):
        t = blocks[i]["b"]
        d, _ = seam_diff(src, t - 0.04, t + 0.04)
        if d is not None:
            base.append(d)
    bmed = pct(base, 0.5)
    bp90 = pct(base, 0.9)

    rows = []
    for k in range(len(segs) - 1):
        _, b_out, _, ib = segs[k]
        a_next, _, ja, _ = segs[k + 1]
        # 帧取在成片接缝两侧：上一段的最后一帧附近、下一段的第一帧附近
        tA = _clamp(b_out - 0.045)
        tB = _clamp(a_next + 0.045)
        d, frac = seam_diff(src, tA, tB)
        ratio = d / bmed if (d is not None and bmed > 0.01) else 0.0
        d = d or 0.0
        frac = frac or 0.0
        # 绝对帧差为主（经验档位来自 2026-12-23 实测），vs_base 只作参考：
        # 自然句缝的帧差本来就很小（只差口型），任何真剪接的比值都会是好几倍，不能拿比值当"跳不跳"。
        if ib + 1 == ja:
            kind = "原序自然续接"
            verdict = "无需处理"
        elif d > 16 or frac >= 0.25:
            kind = "跳接(明显)"
            verdict = "接缝盖 0.3–0.6s 卡/遮罩，或放弃这一搬"
        elif d > 8 or frac >= 0.12:
            kind = "跳接(中等)"
            verdict = "能接；想更稳就盖 0.3s"
        else:
            kind = "跳接(轻微)"
            verdict = "直接接"
        rows.append({"seam": k + 1, "from_block": ib, "to_block": ja, "kind": kind,
                     "diff": round(d or 0, 2), "vs_base": round(ratio, 2),
                     "changed_area": round(frac or 0, 3), "verdict": verdict})

    with open(os.path.join(out_dir, "seams.csv"), "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()) if rows else ["seam"])
        w.writeheader()
        w.writerows(rows)

    # 对照图：每个接缝一行 4 帧：上句接缝前 0.4s / 接缝前 0.045s ｜ 下句接缝后 0.045s / 0.4s 后
    if sheet and rows:
        FW, FH = 240, 428
        frames = []
        for k in range(len(segs) - 1):
            _, b_out, _, _ = segs[k]
            a_next = segs[k + 1][0]
            for t in (_clamp(b_out - 0.4), _clamp(b_out - 0.045), _clamp(a_next + 0.045), _clamp(a_next + 0.4)):
                p = os.path.join(out_dir, f"_f{len(frames):03d}.jpg")
                for k in range(5):
                    subprocess.run([FF, "-y", "-v", "error", "-ss", f"{max(0.0, t - 0.08 * k):.3f}", "-i", src,
                                    "-frames:v", "1", "-vf", f"scale={FW}:{FH}", "-q:v", "3", p],
                                   capture_output=True)
                    if os.path.isfile(p) and os.path.getsize(p) > 0:
                        break
                frames.append(p)
        n = len(rows)
        cmd = [FF, "-y", "-v", "error"]
        for p in frames:
            cmd += ["-i", p]
        fc = []
        for r in range(n):
            fc.append(f"[{r * 4}][{r * 4 + 1}][{r * 4 + 2}][{r * 4 + 3}]hstack=inputs=4[r{r}]")
        fc.append("".join(f"[r{r}]" for r in range(n)) + f"vstack=inputs={n}[o]")
        cmd += ["-filter_complex", ";".join(fc), "-map", "[o]", "-q:v", "3",
                os.path.join(out_dir, "seams.jpg")]
        subprocess.run(cmd)
        for p in frames:
            try:
                os.remove(p)
            except OSError:
                pass

    return bmed, bp90, rows


# ---------- 新字幕 ----------

def write_new_srt(blocks, seq, path):
    t = 0.0
    out = []
    for i, x in enumerate(seq, 1):
        b = blocks[x - 1]
        d = b["b"] - b["a"]
        # 字幕仍对齐原句在其块内的相对位置
        s = t + max(0.0, b["src_in"] - b["a"])
        e = t + min(d, b["src_out"] - b["a"])
        out.append(f"{i}\n{fmt_srt_t(s)} --> {fmt_srt_t(e)}\n{b['text']}\n")
        t += d
    with open(path, "w", encoding="utf-8-sig") as f:
        f.write("\n".join(out))
    return t


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("src")
    ap.add_argument("--srt", default="")
    ap.add_argument("--order", default="")
    ap.add_argument("--out", default="")
    ap.add_argument("--table", action="store_true", help="只打印句块表")
    ap.add_argument("--table-out", default="")
    ap.add_argument("--report-dir", default="", help="给目录则输出 seams.csv / seams.jpg")
    ap.add_argument("--srt-out", default="")
    ap.add_argument("--pin", type=int, default=0,
                    help="前 N 块钉死在最前（口播一般 --pin 1：标题句留在第一句，结果句放第二句起）")
    ap.add_argument("--preroll", type=float, default=0.03)
    ap.add_argument("--fade-ms", type=int, default=10)
    ap.add_argument("--crf", type=int, default=20)
    ap.add_argument("--no-loudnorm", action="store_true")
    ap.add_argument("--no-sheet", action="store_true")
    a = ap.parse_args()

    srt = a.srt or os.path.splitext(a.src)[0] + ".srt"
    dur = probe_dur(a.src)
    blocks = build_blocks(parse_srt(srt), dur, a.preroll)
    tbl = write_table(blocks, a.table_out)
    if a.table or not a.order:
        print(tbl)
        if not a.order:
            print("\n（只出了句块表；给 --order \"新顺序\" 才出片）")
        return 0

    seq = parse_order(a.order, len(blocks))
    if a.pin:
        if seq[:a.pin] != list(range(1, a.pin + 1)):
            print(f"[顺序不合 --pin {a.pin}] 前 {a.pin} 块（标题句）必须原样待在最前面；"
                  f"现在开头是 {seq[:a.pin]}。要搬的段请从第 {a.pin + 1} 块起。")
            return 1
    segs = to_segments(seq, blocks, len(blocks))
    moved = [k for k in range(len(segs) - 1) if segs[k][3] + 1 != segs[k + 1][2]]
    print(f"块 {len(blocks)} → 拼接段 {len(segs)}（比原来合并了 {len(blocks) - len(segs)} 处原序接缝）；新接缝 {len(moved)} 处")
    print("新接缝：" + "、".join(f"{segs[k][3]}→{segs[k + 1][2]}" for k in moved) if moved else "新接缝：无（顺序没变）")

    if a.report_dir:
        bmed, bp90, rows = seam_report(a.src, blocks, segs, a.report_dir, sheet=not a.no_sheet)
        print(f"\n原片自然接缝基准：中位帧差 {bmed:.2f}，p90 {bp90:.2f}（灰度 0–255）")
        for r in rows:
            flag = "" if r["kind"] == "原序自然续接" else "  ←"
            print(f"  接缝{r['seam']}  块{r['from_block']}→块{r['to_block']}  帧差 {r['diff']:>5}  "
                  f"= 基准×{r['vs_base']:<4}  变动面积 {r['changed_area']:.2f}  {r['kind']}  {r['verdict']}{flag}")

    if not a.out:
        return 0
    ok = render(a.src, segs, a.out, crf=a.crf, fade_ms=a.fade_ms, loudnorm=not a.no_loudnorm)
    if not ok:
        print("[失败] ffmpeg 渲染返回非 0")
        return 1
    print(f"成片：{a.out}  {os.path.getsize(a.out) / 1048576:.1f} MB")
    if a.srt_out:
        total = write_new_srt(blocks, seq, a.srt_out)
        print(f"新顺序 SRT：{a.srt_out}（总长 {total:.2f}s）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
