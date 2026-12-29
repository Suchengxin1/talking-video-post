#!/usr/bin/env python3
# -*- coding: utf-8 -*-
r"""把转写稿（.srt）+ 人工断句稿（可选）排成抖音样式的 ASS 字幕。

样式来源：2026-12-11 用户发的参考片（1220×2712 录屏）实测——
白字 + 黄关键词（#F5E965）、黑描边、右下投影、整行右倾、两行居中、底边在画面 85.7%。

两种用法：
  A. 有断句稿（推荐，字不会切在词中间）：
     python make_ass.py 片.srt --script 断句.txt --out 片.ass --video 片.mp4
  B. 没断句稿（全自动，会偶尔切在词中间）：
     python make_ass.py 片.srt --out 片.ass --dump

断句稿写法（一行 = 一条字幕；`|` = 强制换行；`**词**` = 标黄）：
    我在断网禁U盘的情况下|建立了自己的**知识库**
    但是用起来之后|我发现有一些问题

判据：每行 ≤12 字；关键词一句最多 2 个；字幕不压到画面底部 UI（MarginV=14.3% 屏高）。
"""
import argparse
import difflib
import json
import os
import re
import subprocess
import sys

try:                                     # 和 skill 里其它脚本共用一套 ffmpeg 定位
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import _env as _E
    _FFPROBE = _E.FFPROBE or "ffprobe"
except Exception:
    _FFPROBE = "ffprobe"

PUNCT_END = "。？！"
PUNCT_SOFT = "，、；：,.?!;:"
PUNCT_ALL = "，。、；：,.?!;: \u3000"

FONT_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "vendor", "fonts")
FONT_NAME = "DouyinSans"
YELLOW = "F5E965"          # 参考片实测 #F5E965
REF_W = 1220.0             # 参考片宽度
FS_RATIO = 0.089           # 单字宽 ≈8% 屏宽（参考片 1220 宽 99px）；本机字体 advance≈0.91em


def log(m):
    print(m, file=sys.stderr, flush=True)


def probe_size(path):
    try:
        out = subprocess.run(
            [_FFPROBE, "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=width,height", "-of", "csv=p=0:s=x", path],
            capture_output=True, text=True, timeout=30).stdout.strip()
        w, h = out.split("x")[:2]
        return int(w), int(h)
    except Exception:
        return None, None


def parse_srt(path):
    raw = open(path, encoding="utf-8-sig").read().replace("\r\n", "\n")
    cues = []
    for block in re.split(r"\n\s*\n", raw.strip()):
        lines = [x for x in block.split("\n") if x.strip()]
        m = re.search(r"(\d+):(\d+):(\d+)[,.](\d+)\s*-->\s*(\d+):(\d+):(\d+)[,.](\d+)", block)
        if not m or len(lines) < 2:
            continue
        g = [int(x) for x in m.groups()]
        start = g[0] * 3600 + g[1] * 60 + g[2] + g[3] / 1000
        end = g[4] * 3600 + g[5] * 60 + g[6] + g[7] / 1000
        text = "".join(l for l in lines
                       if "-->" not in l and not re.fullmatch(r"\d+", l.strip())).strip()
        if text:
            cues.append((start, end, text))
    return cues


def strip_filler(s):
    """删口癖。只删独立出现的 呃/嗯/额，不删词里的字。"""
    s = re.sub(r"[呃嗯额]+(?=[，。、；：？！,]|$)", "", s)
    s = re.sub(r"(?<=[，。、；：？！,])(呃|嗯|额)+", "", s)
    return s


def norm(s):
    """对齐用：只留字和数字，大小写拉平。"""
    return re.sub(r"[\s" + PUNCT_ALL + r"]", "", s).lower()


def build_timeline(cues):
    chars, ts, te = [], [], []
    for start, end, text in cues:
        n = len(text)
        if not n:
            continue
        d = max(end - start, 0.001)
        for i, ch in enumerate(text):
            chars.append(ch)
            ts.append(start + d * i / n)
            te.append(start + d * (i + 1) / n)
    return "".join(chars), ts, te


def read_script(path):
    """断句稿 → [(显示行列表, 关键词列表, 原文)]。"""
    events = []
    for raw in open(path, encoding="utf-8-sig").read().splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        kws = re.findall(r"\*\*(.+?)\*\*", line)
        plain = line.replace("**", "")
        if "|" in plain:
            parts = [p.strip() for p in plain.split("|") if p.strip()]
        else:
            parts = [plain]
        events.append((parts, kws, plain.replace("|", "")))
    return events


def align_times(events, asr_text, ts, te):
    """用 difflib 把我改过字的断句稿对回 ASR 的逐字时间轴。

    改字、删口癖都不会把整条丢掉：对得上的字用 ASR 时间，对不上的按前后插值。
    """
    a, orig = [], []          # 归一化文本 + 每个字在原串里的下标（标点被丢掉，下标不能直接用）
    for i, ch in enumerate(asr_text):
        if ch in PUNCT_ALL or ch.isspace():
            continue
        a.append(ch.lower())
        orig.append(i)
    a = "".join(a)
    b = []
    idx = []          # b 的每个字属于第几条 event
    for ei, (parts, kws, plain) in enumerate(events):
        for ch in norm(plain):
            b.append(ch)
            idx.append(ei)
    sm = difflib.SequenceMatcher(None, a, b, autojunk=False)
    tmap = [None] * len(b)
    for i, j, n in sm.get_matching_blocks():
        for k in range(n):
            o = orig[i + k] if i + k < len(orig) else None
            tmap[j + k] = (ts[o] if o is not None else None,
                           te[o] if o is not None else None)
    # 插值
    for k in range(len(b)):
        if tmap[k] is None:
            p = k - 1
            while p >= 0 and tmap[p] is None:
                p -= 1
            q = k + 1
            while q < len(b) and tmap[q] is None:
                q += 1
            if p >= 0 and q < len(b):
                s0, _ = tmap[p]
                s1, _ = tmap[q]
                tmap[k] = (s0 + (s1 - s0) * (k - p) / (q - p), None)
            elif p >= 0:
                tmap[k] = (tmap[p][0] + 0.12 * (k - p), None)
            elif q < len(b):
                tmap[k] = (max(tmap[q][0] - 0.12 * (q - k), 0), None)
            else:
                tmap[k] = (0.0, None)
    out = []
    for ei in range(len(events)):
        pos = [k for k, x in enumerate(idx) if x == ei]
        if not pos:
            continue
        start = tmap[pos[0]][0]
        last = pos[-1]
        end = tmap[last][1] or (tmap[last][0] + 0.30)
        out.append((start, end, ei))
    # 修边界：后一条不能早于前一条结束，且条与条之间不重叠
    fixed = []
    for n_, (s, e, ei) in enumerate(out):
        s = max(s, fixed[-1][1] if fixed else 0)
        if n_ + 1 < len(out):
            e = max(e, s + 0.5)
            e = min(e, out[n_ + 1][0]) if out[n_ + 1][0] > s else e
        fixed.append((s, max(e, s + 0.4), ei))
    return fixed


def split_chunks(text, max_chars=20, min_chars=6):
    chunks, i, n = [], 0, len(text)
    while i < n:
        if text[i] in PUNCT_ALL and not chunks:
            i += 1
            continue
        j = min(i + max_chars, n)
        if j >= n:
            cut = n
        else:
            window = text[i + min_chars:j]
            pos = max((k for k, c in enumerate(window) if c in PUNCT_SOFT), default=-1)
            if pos >= 0:
                cut = i + min_chars + pos + 1
            elif j - i > min_chars and n - j < min_chars:
                cut = n
            else:
                cut = j
        if text[i:cut].strip():
            chunks.append((i, cut, text[i:cut]))
        i = cut
    return chunks


def split_lines(chunk, line_chars=11):
    c = chunk.strip("，、；： ")
    if len(c) <= line_chars:
        return [c]
    best, best_score = None, 1e9
    for k in range(max(1, len(c) - line_chars), min(line_chars, len(c) - 1) + 1):
        left, right = c[:k], c[k:]
        if len(left) > line_chars or len(right) > line_chars:
            continue
        score = abs(len(left) - len(right))
        if left and left[-1] in PUNCT_SOFT:
            score -= 6
        if right and right[0] in PUNCT_SOFT:
            score -= 2
        if score < best_score:
            best, best_score = k, score
    if best is None:
        best = min(line_chars, (len(c) + 1) // 2)
    return [c[:best].strip("，、；： "), c[best:].strip("，、；： ")]


def esc(s):
    return s.replace("\\", "\\\\").replace("{", "(").replace("}", ")")


def ass_time(t):
    t = max(t, 0)
    cs = int(round(t * 100))
    h, cs = divmod(cs, 360000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{h:d}:{m:02d}:{s:02d}.{cs:02d}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("srt")
    ap.add_argument("--out", required=True)
    ap.add_argument("--script", help="人工断句稿；不给就走全自动切句")
    ap.add_argument("--video", help="用来取分辨率；不给就用 --size")
    ap.add_argument("--size", default="896x1600")
    ap.add_argument("--dump", action="store_true", help="只打印切句，不出 ass")
    ap.add_argument("--max-chars", type=int, default=20)
    ap.add_argument("--font-scale", type=float, default=1.0,
                    help="字号缩放；0.85=小一圈（描边/投影/行距等比缩）")
    ap.add_argument("--per-line", action="store_true",
                    help="逐行各自出现时间（第1行说到才出、第2行说到才出，一起到本页结束）；需配合 --script")
    a = ap.parse_args()

    cues = parse_srt(a.srt)
    if not cues:
        sys.exit("没解析出字幕，检查 srt 格式")
    cues = [(s, e, strip_filler(t)) for s, e, t in cues]
    cues = [(s, e, t) for s, e, t in cues if t.strip()]
    asr_text, ts, te = build_timeline(cues)

    W, H = (int(a.size.split("x")[0]), int(a.size.split("x")[1]))
    if a.video:
        pw, ph = probe_size(a.video)
        if pw and ph:
            W, H = pw, ph

    if a.script:
        ev = read_script(a.script)
        if a.per_line:
            # 逐行各自对时间：把每页的每一行展平成独立事件去对齐。
            # 行 start = 这一行自己说到的时间；行 end = 本页最后一行说完的时间（同页几行一起收）。
            flat = []
            for parts, kws, plain in ev:
                for ln in parts:
                    flat.append(([ln], kws, ln))
            timed = align_times(flat, asr_text, ts, te)
            line_t = {ei: (s, e) for s, e, ei in timed}
            events = []
            idx = 0
            for parts, kws, plain in ev:
                n = len(parts)
                eis = list(range(idx, idx + n))
                idx += n
                page_end = max(line_t[ei][1] for ei in eis)
                for i, ei in enumerate(eis):
                    events.append((line_t[ei][0], page_end, parts[i], kws, (i, n)))
        else:
            timed = align_times(ev, asr_text, ts, te)
            events = []
            for s, e, ei in timed:
                parts, kws, plain = ev[ei]
                # 用户写了 | 就照用户的断行，否则自动切
                text = "|".join(parts) if len(parts) > 1 else parts[0]
                events.append((s, e, text, kws))
    else:
        chunks = split_chunks(asr_text, a.max_chars)
        events = [(ts[min(s, len(ts) - 1)], te[min(max(e - 1, 0), len(te) - 1)], c, [])
                  for s, e, c in chunks]

    if a.dump:
        for i, ev in enumerate(events, 1):
            s, e, text, kws = ev[:4]
            print(f"{i:02d} [{ass_time(s)} → {ass_time(e)}] {text}  {kws or ''}")
        return

    # 断句稿写了 | 就照写的断行；只有一行但超 12 字，build_ass 会自动切两行
    prepared = []
    for ev in events:
        s, e, text, kws = ev[:4]
        extra = ev[4:]
        if "|" in text:
            prepared.append((s, e, "\x00".join(text.split("|")), kws) + extra)
        else:
            prepared.append((s, e, text, kws) + extra)

    ass = build_ass(prepared, W, H, scale=a.font_scale)
    open(a.out, "w", encoding="utf-8").write(ass)
    log(f"写出 {a.out}：{len(events)} 条 / {W}x{H} / 字号 {int(round(FS_RATIO*W*a.font_scale))}")


def build_ass(events, W, H, font=FONT_NAME, scale=1.0):
    """events: (start, end, text, kws)，text 里的 \\x00 表示已断好行。

    每行单独一条 Dialogue，用 \\an2\\pos 定死在算出来的 y 上——
    这样行距由我控制，不受字体自带 line-height 影响（参考片的行距几乎是贴着的）。
    """
    fs = int(round(FS_RATIO * W * scale))
    outline = max(2, round(0.0100 * W * scale))
    shadow = max(1, round(0.0060 * W * scale))
    pitch = round(1.03 * fs)                 # 行距/行基线间距
    base_y = int(round(0.855 * H))           # 最后一行文字的底边
    spacing = 1 if W >= 800 else 0
    yc = "&H00" + YELLOW[4:6] + YELLOW[2:4] + YELLOW[0:2]
    wc = "&H00FFFFFF"
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 2
ScaledBorderAndShadow: yes
YCbCr Matrix: TV.709

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cap,{font},{fs},&H00FFFFFF,&H00FFFFFF,&H00000000,&H78000000,0,0,0,0,100,100,{spacing},0,1,{outline},{shadow},2,48,48,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines = []
    for ev in events:
        start, end, text, kws = ev[:4]
        slot = ev[4] if len(ev) > 4 else None      # (i, n)：逐行模式，这一行是第 i 行 / 本页共 n 行
        if slot is None:
            parts = text.split("\x00") if "\x00" in text else split_lines(text)
            parts = [p for p in parts if p]
            n = len(parts)
            items = [(p, base_y - (n - 1 - i) * pitch) for i, p in enumerate(parts)]
        else:
            i, n = slot
            items = [(text, base_y - (n - 1 - i) * pitch)]
        for ln, y in items:
            ln_e = esc(ln)
            for w in kws:
                if w and w in ln_e:
                    ln_e = ln_e.replace(w, "{\\c" + yc + "}" + w + "{\\c" + wc + "}", 1)
                    break
            if len(ln) * 0.93 * fs > W * 0.97:
                log(f"警告：这行太宽可能出画（{len(ln)} 字）：{ln}")
            lines.append(
                f"Dialogue: 0,{ass_time(start)},{ass_time(end)},Cap,,0,0,0,,"
                f"{{\\an2\\pos({W // 2},{y})\\fax-0.14}}{ln_e}")
    return head + "\n".join(lines) + "\n"


if __name__ == "__main__":
    main()
