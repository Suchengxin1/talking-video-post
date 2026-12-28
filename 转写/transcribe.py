#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""离线转写：本地音视频 → 带时间码的中文台词稿（.srt + .md）。

用法：
    python transcribe.py <媒体路径> [--out 目录]

依赖（本机已装好，别重装）：
    python  vendor/transcribe/venv/Scripts/python.exe   （先跑 scripts/setup_transcribe.py）
    ffmpeg  vendor/ffmpeg/bin/ffmpeg.exe   （先跑 scripts/setup_ffmpeg.py）
    模型    vendor/transcribe/models/sensevoice-onnx/model.int8.onnx + tokens.txt
            vendor/transcribe/models/silero/silero_vad.onnx

流程：ffmpeg 抽 16k 单声道 wav → silero VAD 断句 → 逐段 SenseVoice decode
      → 按段首/段尾算时间码 → 写 .srt（UTF-8 BOM，播放器认）+ .md（[mm:ss.s] 对齐）。

退出码：0 成功；2 输入/依赖错误；3 无人声（不产生空转写）。
"""
from __future__ import annotations

import argparse
import glob
import html
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import wave
from datetime import datetime

MEDIA_EXT = {".mp4", ".mov", ".m4v", ".mkv", ".avi", ".flv", ".webm",
             ".wav", ".mp3", ".m4a", ".aac", ".flac", ".ogg", ".opus", ".wma"}

DEFAULT_FFMPEG = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "vendor", "ffmpeg", "bin", "ffmpeg.exe")
DEFAULT_MODEL_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "vendor", "transcribe", "models")

# --frames 用：单帧宽、宫格单格宽/列数、对照页宽度
FRAME_W = 480
GRID_W = 260
GRID_COL = 4
PAGE_W = 1100


def log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def die(msg: str, code: int = 2) -> "NoReturn":
    print("错误：" + msg, flush=True)
    sys.exit(code)


def find_ffmpeg(explicit: str | None) -> tuple[str, str]:
    cand = []
    if explicit:
        cand.append(explicit)
    if os.environ.get("FFMPEG"):
        cand.append(os.environ["FFMPEG"])
    cand.append(DEFAULT_FFMPEG)
    w = shutil.which("ffmpeg")
    if w:
        cand.append(w)
    for p in cand:
        if p and os.path.isfile(p):
            d = os.path.dirname(p)
            probe = os.path.join(d, "ffprobe.exe" if os.name == "nt" else "ffprobe")
            return p, probe if os.path.isfile(probe) else ""
    die("找不到 ffmpeg。用 --ffmpeg 指定，或设环境变量 FFMPEG。")
    return "", ""


def probe(ffprobe: str, path: str) -> tuple[float, bool]:
    """返回 (时长秒, 是否有音轨)。"""
    if not ffprobe:
        return 0.0, True
    try:
        out = subprocess.run(
            [ffprobe, "-v", "error", "-show_entries",
             "format=duration:stream=codec_type", "-of", "default=nw=1:nk=1", path],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    except Exception:
        return 0.0, True
    dur, has_audio = 0.0, False
    for line in out.stdout.splitlines():
        s = line.strip()
        if s == "audio":
            has_audio = True
        else:
            try:
                v = float(s)
                if v > dur:
                    dur = v
            except ValueError:
                pass
    return dur, has_audio


def extract_wav(ffmpeg: str, src: str, dst: str) -> None:
    cmd = [ffmpeg, "-nostdin", "-v", "error", "-y", "-i", src,
           "-vn", "-ac", "1", "-ar", "16000", "-acodec", "pcm_s16le", "-f", "wav", dst]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0 or not os.path.isfile(dst) or os.path.getsize(dst) < 1000:
        tail = (r.stderr or "").strip().splitlines()[-3:]
        die("抽音轨失败：" + (" / ".join(tail) if tail else "ffmpeg 返回非 0"))


def read_wav(path: str):
    """返回 (int16 数组, 采样率)，不依赖 numpy。"""
    import array
    with wave.open(path, "rb") as wf:
        ch, width, rate, n = wf.getnchannels(), wf.getsampwidth(), wf.getframerate(), wf.getnframes()
        raw = wf.readframes(n)
    if rate != 16000 or ch != 1 or width != 2:
        die(f"wav 参数异常：{rate}Hz / {ch}声道 / {width*8}bit")
    arr = array.array("h")
    arr.frombytes(raw)
    return arr, rate


def iter_chunks(arr, chunk_frames: int):
    for i in range(0, len(arr), chunk_frames):
        yield i, arr[i:i + chunk_frames]


def fmt_srt(t: float) -> str:
    if t < 0:
        t = 0.0
    ms = int(round(t * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def fmt_md(t: float) -> str:
    if t < 0:
        t = 0.0
    total = int(round(t * 10)) / 10.0
    m = int(total // 60)
    s = total - m * 60
    return f"{m:02d}:{s:04.1f}"


def fmt_dur(t: float) -> str:
    return fmt_md(t)


CJK = re.compile(r"[\u4e00-\u9fff]")
PUNCT = set("，。！？；：、,.!?;:…")
PUNCT_ONLY = re.compile(r"^[\s\W_]+$", re.UNICODE)


def clean_text(t: str) -> str:
    t = (t or "").replace("\u200b", "").strip()
    t = re.sub(r"<\|[^|]*\|>", "", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t


def split_with_offsets(text: str, max_chars: int) -> list[tuple[str, int]]:
    """按标点把长句切到 max_chars 以内；返回 [(片段, 起始字符下标)]。"""
    if len(text) <= max_chars:
        return [(text, 0)]
    # 1) 先按标点切碎（标点跟在前一片尾部）
    frags: list[tuple[str, int]] = []
    start = 0
    for i, ch in enumerate(text):
        if ch in PUNCT:
            if i + 1 > start:
                frags.append((text[start:i + 1], start))
            start = i + 1
    if start < len(text):
        frags.append((text[start:], start))

    # 2) 贪心合并；单片超长再按字数硬切（不切开英文单词）
    out: list[tuple[str, int]] = []
    buf, buf_off = "", 0
    for frag, off in frags:
        if not buf:
            buf, buf_off = frag, off
        elif len(buf) + len(frag) <= max_chars:
            buf += frag
        else:
            out.append((buf, buf_off))
            buf, buf_off = frag, off
        while len(buf) > max_chars:
            cut = _cut_point(buf, max_chars)
            out.append((buf[:cut], buf_off))
            buf, buf_off = buf[cut:], buf_off + cut
    if buf:
        out.append((buf, buf_off))
    # 3) 去掉空片，首片不许以标点开头（并到前一片）
    cleaned: list[tuple[str, int]] = []
    for piece, off in out:
        if not piece:
            continue
        if cleaned and piece[0] in PUNCT:
            prev, prev_off = cleaned[-1]
            cleaned[-1] = (prev + piece[0], prev_off)
            piece = piece[1:]
            off += 1
            if not piece:
                continue
        cleaned.append((piece, off))
    return cleaned or [(text, 0)]


def _cut_point(s: str, max_chars: int) -> int:
    cut = max_chars
    if cut < len(s) and s[cut - 1].isascii() and s[cut - 1].isalnum() \
            and s[cut].isascii() and s[cut].isalnum():
        j = cut
        while j < len(s) and s[j].isascii() and s[j].isalnum():
            j += 1
        if j - 0 <= max_chars + 12:
            cut = j
    return cut


def char_times_from_tokens(text: str, tokens, times, seg_start: float):
    """把 token 时间戳摊到每个字符上；对不齐就返回 None。"""
    if not tokens or len(tokens) != len(times):
        return None
    ct: list[float] = []
    for tok, tm in zip(tokens, times):
        if tok.startswith("<|"):
            continue
        ct.extend([seg_start + tm] * len(tok))
    if len(ct) != len(text):
        return None
    return ct


def build_records(segments, max_chars: int):
    """segments: [(start, end, text, char_times|None)] → [(start, end, text)]，时间码单调。"""
    recs: list[tuple[float, float, str]] = []
    for start, end, text, ct in segments:
        text = clean_text(text)
        if not text or PUNCT_ONLY.match(text) or not CJK.search(text):
            continue
        if recs and text == recs[-1][2] and start - recs[-1][1] < 0.5:
            continue  # 连续重复，多半是幻觉
        parts = split_with_offsets(text, max_chars)
        if len(parts) == 1:
            recs.append((start, max(end, start + 0.3), text))
            continue
        span = max(end - start, 0.4 * len(parts))
        weights = [max(len(p), 1) for p, _o in parts]
        total_w = sum(weights)
        acc = 0.0
        for k, (p, off) in enumerate(parts):
            if ct and off < len(ct):
                s = ct[off]
                if k == 0 and s - start > 0.35:
                    s = start  # 首句时间戳常偏晚，用 VAD 起点夹回来
                nxt = parts[k + 1][1] if k + 1 < len(parts) else len(ct)
                if nxt < len(ct):
                    e = ct[nxt]
                else:
                    e = max(end, s + 0.3)
            else:
                d = span * weights[k] / total_w
                s = start + acc
                e = s + d
                acc += d
            recs.append((s, max(e, s + 0.2), p))
    # 单调 + 首尾夹紧
    fixed = []
    prev_end = -1.0
    for i, (s, e, tex) in enumerate(recs):
        s = max(s, prev_end + 0.001) if prev_end >= 0 else max(s, 0.0)
        e = max(e, s + 0.2)
        fixed.append((s, e, tex))
        prev_end = e
    return fixed


def frame_time_name(t: float) -> str:
    return fmt_md(t).replace(":", "-")          # 00:01.8 → 00-01.8


def make_frames(ffmpeg: str, src: str, recs, out_dir: str, stem: str, duration: float):
    """每句抽一帧（开口 +0.15s），返回 (目录, [(序号, 时间, 台词, 文件名)])。"""
    frames_dir = os.path.join(out_dir, stem + "-frames")
    os.makedirs(frames_dir, exist_ok=True)
    for old in glob.glob(os.path.join(frames_dir, "*.jpg")):
        try:
            os.remove(old)
        except OSError:
            pass

    items = []
    for i, (s, _e, text) in enumerate(recs, 1):
        t = s + 0.15
        if t >= duration:
            t = max(duration - 0.05, 0.0)
        name = f"{i:04d}_{frame_time_name(t)}.jpg"
        dst = os.path.join(frames_dir, name)
        cmd = [ffmpeg, "-nostdin", "-v", "error", "-y",
               "-ss", f"{t:.3f}", "-i", src, "-frames:v", "1",
               "-vf", f"scale={FRAME_W}:-2", "-q:v", "3", dst]
        r = subprocess.run(cmd, capture_output=True, text=True,
                           encoding="utf-8", errors="replace")
        if r.returncode != 0 or not os.path.isfile(dst) or os.path.getsize(dst) < 1024:
            tail = " / ".join((r.stderr or "").strip().splitlines()[-2:]) or f"rc={r.returncode}"
            log(f"      [跳过] 第{i}句 {fmt_md(s)} 抽帧失败：{tail}")
            continue
        items.append((i, t, text, name))
    return frames_dir, items


def write_contact_sheet(path: str, stem: str, src: str, duration: float,
                        total: int, items) -> None:
    """一页对照表：时间码 | 缩略图 | 台词。图片走相对路径。"""
    from urllib.parse import quote
    rows = []
    for i, t, text, name in items:
        rel = quote(f"{stem}-frames/{name}", safe="/")
        rows.append(
            f'        <tr><td class="tc">[{fmt_md(t)}]</td>'
            f'<td class="im"><img src="{rel}" alt="第{i}句"></td>'
            f'<td class="tx">{html.escape(text)}</td></tr>')

    body = "\n".join(rows) if rows else '        <tr><td colspan="3">没有抽到帧</td></tr>'
    doc = f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<title>{html.escape(stem)} · 台词对照</title>
<style>
  html,body{{margin:0;padding:0;background:#fff;color:#111;}}
  body{{font-family:"Microsoft YaHei","PingFang SC","Noto Sans CJK SC","Source Han Sans SC",sans-serif;}}
  .wrap{{width:{PAGE_W}px;margin:0 auto;padding:28px 0 60px;}}
  h1{{font-size:22px;margin:0 0 6px;}}
  .meta{{font-size:13px;color:#666;margin:0 0 18px;line-height:1.7;}}
  table{{border-collapse:collapse;width:100%;table-layout:fixed;}}
  th{{text-align:left;font-size:13px;color:#888;font-weight:400;
      border-bottom:2px solid #ddd;padding:6px 8px;}}
  td{{border-bottom:1px solid #ececec;padding:10px 8px;vertical-align:top;font-size:16px;line-height:1.55;}}
  td.tc{{width:96px;color:#0a7d4f;white-space:nowrap;font-variant-numeric:tabular-nums;font-size:15px;}}
  td.im{{width:{FRAME_W // 2 + 24}px;}}
  td.im img{{display:block;width:{FRAME_W // 2}px;height:auto;border-radius:4px;background:#f2f2f2;}}
  td.tx{{white-space:pre-wrap;word-break:break-word;}}
  @media print{{.wrap{{width:auto;padding:0}} td{{page-break-inside:avoid}}}}
</style>
</head>
<body><div class="wrap">
<h1>台词对照 · {html.escape(stem)}</h1>
<p class="meta">源文件：{html.escape(src)}<br>
时长：{fmt_dur(duration)}（{duration:.1f} 秒）　句数：{total}　抽到帧：{len(items)}<br>
帧时间 = 该句开口 + 0.15s；图在本页同级的 <code>{html.escape(stem)}-frames\\</code> 里。</p>
<table>
      <colgroup><col style="width:100px"><col style="width:{FRAME_W // 2 + 28}px"><col></colgroup>
      <thead><tr><th>时间</th><th>画面</th><th>台词</th></tr></thead>
      <tbody>
{body}
      </tbody>
</table>
</div></body></html>
"""
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(doc)


def make_grid(ffmpeg: str, out_dir: str, frames_dir: str, items, dst: str) -> None:
    """每帧缩到宽 260，4 列拼一张。（本机 ffmpeg 不支持 glob，用 concat 列表）"""
    if not items:
        log("      [跳过] 没有帧，宫格图不生成")
        return
    lst = os.path.join(out_dir, ".frames-list.txt")
    with open(lst, "w", encoding="utf-8", newline="\n") as f:
        for _i, _t, _text, name in items:
            p = os.path.join(frames_dir, name).replace("\\", "/").replace("'", r"'\''")
            f.write(f"file '{p}'\n")
    rows = (len(items) + GRID_COL - 1) // GRID_COL
    cmd = [ffmpeg, "-nostdin", "-v", "error", "-y", "-f", "concat", "-safe", "0",
           "-i", lst, "-vf", f"scale={GRID_W}:-2,tile={GRID_COL}x{rows}",
           "-frames:v", "1", "-q:v", "3", dst]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    try:
        os.remove(lst)
    except OSError:
        pass
    if r.returncode != 0 or not os.path.isfile(dst):
        tail = " / ".join((r.stderr or "").strip().splitlines()[-2:]) or f"rc={r.returncode}"
        log(f"      [跳过] 宫格图生成失败：{tail}")
        return
    log(f"      宫格 {GRID_COL} 列 × {rows} 行")


def run(args) -> int:
    t_start = time.time()
    src = os.path.abspath(args.media)
    if not os.path.isfile(src):
        die(f"文件不存在：{src}")
    if os.path.splitext(src)[1].lower() not in MEDIA_EXT:
        log(f"提示：扩展名 {os.path.splitext(src)[1]} 不在常见清单里，仍按音视频尝试。")

    ffmpeg, ffprobe = find_ffmpeg(args.ffmpeg)
    dur, has_audio = probe(ffprobe, src)
    if not has_audio:
        die("这个文件没有音轨（纯视频/纯图片），没有可转写的声音。", 3)

    model_dir = os.path.abspath(args.model_dir)
    asr_model = os.path.join(model_dir, "sensevoice-onnx", "model.int8.onnx")
    tokens = os.path.join(model_dir, "sensevoice-onnx", "tokens.txt")
    vad_model = os.path.join(model_dir, "silero", "silero_vad.onnx")
    for p, what in ((asr_model, "ASR 模型"), (tokens, "tokens.txt"), (vad_model, "VAD 模型")):
        if not os.path.isfile(p):
            die(f"{what} 不存在：{p}（用 --model-dir 指定模型根目录）")

    try:
        import sherpa_onnx
    except ImportError:
        die("当前 python 没有 sherpa_onnx。先跑 scripts/setup_transcribe.py，再用它建的 venv 里的 python 跑。")

    out_dir = os.path.abspath(args.out) if args.out else os.path.dirname(src)
    os.makedirs(out_dir, exist_ok=True)
    stem = args.name or os.path.splitext(os.path.basename(src))[0]
    srt_path = os.path.join(out_dir, stem + ".srt")
    md_path = os.path.join(out_dir, stem + ".md")

    tmpdir = tempfile.gettempdir()
    wav_path = os.path.join(tmpdir, f"asr_{os.getpid()}_{int(time.time())}.wav")
    try:
        log(f"[1/4] 抽音轨 → 16k 单声道 wav（{dur:.1f}s 源）")
        t0 = time.time()
        extract_wav(ffmpeg, src, wav_path)
        audio, rate = read_wav(wav_path)
        audio_dur = len(audio) / float(rate)
        if audio_dur < 0.2:
            die("音轨长度接近 0，没有可转写的内容。", 3)
        peak = max(abs(max(audio)), abs(min(audio))) / 32768.0 if len(audio) else 0.0
        if peak < 0.005:
            die(f"音轨是静音（峰值 {peak:.4f}），没有可转写的人声。", 3)
        log(f"      完成 {time.time()-t0:.1f}s，音频 {audio_dur:.1f}s，峰值 {peak:.3f}")

        log("[2/4] 载入模型")
        t0 = time.time()
        recognizer = sherpa_onnx.OfflineRecognizer.from_sense_voice(
            model=asr_model, tokens=tokens, num_threads=args.threads,
            use_itn=True, language="zh", debug=False)

        cfg = sherpa_onnx.VadModelConfig()
        cfg.silero_vad.model = vad_model
        cfg.silero_vad.threshold = args.vad_threshold
        cfg.silero_vad.min_silence_duration = args.min_silence
        cfg.silero_vad.min_speech_duration = 0.2
        cfg.silero_vad.max_speech_duration = args.max_segment
        cfg.sample_rate = 16000
        cfg.num_threads = max(1, args.threads // 2)
        vad = sherpa_onnx.VoiceActivityDetector(cfg, buffer_size_in_seconds=120)
        log(f"      完成 {time.time()-t0:.1f}s")

        log("[3/4] VAD 断句 + 逐段识别")
        t0 = time.time()
        window = cfg.silero_vad.window_size or 512
        raw_segments: list[tuple[float, float, str]] = []
        voiced = 0.0
        total = len(audio)

        def consume() -> None:
            nonlocal voiced
            while not vad.empty():
                seg = vad.front
                samples = seg.samples
                n = len(samples)
                st = seg.start / 16000.0
                en = st + n / 16000.0
                voiced += n / 16000.0
                vad.pop()
                if n < 1600:  # <0.1s，忽略
                    continue
                s = recognizer.create_stream()
                s.accept_waveform(16000, samples)
                recognizer.decode_stream(s)
                r = s.result
                txt = r.text if r else ""
                ct = char_times_from_tokens(txt, r.tokens, r.timestamps, st) \
                    if (r and txt and txt == clean_text(txt)) else None
                raw_segments.append((st, en, txt, ct))

        for i in range(0, total, window):
            vad.accept_waveform(audio[i:i + window])
            consume()
            if total > 16000 * 60 and (i // window) % 3000 == 0:
                log(f"      …{i/16000:.0f}s / {audio_dur:.0f}s，已出 {len(raw_segments)} 段")
        vad.flush()
        consume()
        log(f"      完成 {time.time()-t0:.1f}s，人声 {voiced:.1f}s，原始段 {len(raw_segments)}")

        if voiced < 0.5 or not raw_segments:
            die("整段没检测到人声（VAD 命中 0 段），没有可转写的内容。", 3)

        recs = build_records(raw_segments, args.max_chars)
        if not recs:
            die("识别结果为空（有声音但没有可用的中文台词）。", 3)

        log("[4/4] 写文件")
        with open(srt_path, "w", encoding="utf-8-sig", newline="\n") as f:
            for i, (s, e, text) in enumerate(recs, 1):
                f.write(f"{i}\n{fmt_srt(s)} --> {fmt_srt(e)}\n{text}\n\n")

        stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
        lines = [
            f"# 台词稿 · {stem}", "",
            f"- 源文件：`{src}`",
            f"- 时长：{fmt_dur(audio_dur)}（{audio_dur:.1f} 秒）",
            f"- 句数：{len(recs)}",
            f"- 模型：SenseVoice-Small int8（sherpa-onnx {getattr(sherpa_onnx, '__version__', '?')}）"
            f" + silero VAD；language=zh，use_itn=True",
            f"- 生成：{stamp}，耗时 {time.time()-t_start:.1f}s",
            "- 提醒：ASR 逐字稿未校对。人名、数字、专有名词要对着原片核一遍再当文案用。",
            "", "## 台词", "",
        ]
        for s, _e, text in recs:
            lines.append(f"- [{fmt_md(s)}] {text}")
        lines.append("")
        with open(md_path, "w", encoding="utf-8", newline="\n") as f:
            f.write("\n".join(lines))

        print(f"完成：{len(recs)} 句 / {audio_dur:.1f}s，耗时 {time.time()-t_start:.1f}s")
        print(f"  SRT → {srt_path}")
        print(f"  MD  → {md_path}")

        if args.frames:
            log("[5/5] 抽每句一帧 → 对照页 → 宫格")
            t0 = time.time()
            frames_dir, items = make_frames(ffmpeg, src, recs, out_dir, stem, audio_dur)
            html_path = os.path.join(out_dir, stem + "-对照.html")
            write_contact_sheet(html_path, stem, src, audio_dur, len(recs), items)
            grid_path = os.path.join(out_dir, stem + "-宫格.jpg")
            make_grid(ffmpeg, out_dir, frames_dir, items, grid_path)
            log(f"      完成 {time.time()-t0:.1f}s，{len(items)}/{len(recs)} 帧")
            print(f"  帧 → {frames_dir}（{len(items)}/{len(recs)} 张）")
            print(f"  HTML → {html_path}")
            if os.path.isfile(grid_path):
                print(f"  宫格 → {grid_path}")
        return 0
    finally:
        if args.keep_wav:
            log(f"保留音频：{wav_path}")
        else:
            try:
                os.remove(wav_path)
            except OSError:
                pass


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8")
            sys.stderr.reconfigure(encoding="utf-8")
        except Exception:
            pass
    ap = argparse.ArgumentParser(description="离线转写：音视频 → 带时间码的中文台词稿（.srt + .md）")
    ap.add_argument("media", help="本地音视频路径（mp4/mov/wav/mp3…）")
    ap.add_argument("--out", default=None, help="输出目录，默认与源文件同目录")
    ap.add_argument("--name", default=None, help="输出文件名（不含扩展名），默认取源文件名")
    ap.add_argument("--model-dir", default=DEFAULT_MODEL_DIR, help="模型根目录")
    ap.add_argument("--ffmpeg", default=None, help="ffmpeg.exe 路径")
    ap.add_argument("--threads", type=int, default=2, help="识别线程数，默认 2")
    ap.add_argument("--max-chars", type=int, default=18, help="单条字幕最多字数，默认 18")
    ap.add_argument("--min-silence", type=float, default=0.35, help="VAD 判静音时长，默认 0.35s")
    ap.add_argument("--max-segment", type=float, default=15.0, help="VAD 单段上限，默认 15s")
    ap.add_argument("--vad-threshold", type=float, default=0.5, help="VAD 阈值，默认 0.5")
    ap.add_argument("--keep-wav", action="store_true", help="保留中间 wav 便于排查")
    ap.add_argument("--frames", action="store_true",
                    help="额外抽每句一帧，出 <stem>-frames\\、<stem>-对照.html、<stem>-宫格.jpg")
    args = ap.parse_args()
    sys.exit(run(args))


if __name__ == "__main__":
    main()
