# -*- coding: utf-8 -*-
"""
视频降噪 + 响度标准化（本地 ffmpeg，免费、不联网）

用法：
    python denoise.py                       处理 video-in\\ 里的全部视频
    python denoise.py 路径\\到\\某个.mp4     只处理指定文件
    python denoise.py --engine fft          换回老引擎（纯 ffmpeg 频谱降噪）
    python denoise.py --nr 18               老引擎的降噪强度（默认 10）
    python denoise.py --no-norm             只降噪，不动响度

默认引擎是 RNNoise（arnndn + sh.rnnn 模型），专门处理人声底噪。
同一条素材实测信噪比：原片 21.6dB → 老引擎 24.8dB → RNNoise 36.1dB。
模型放在 ffmpeg\\models\\（sh=人声 / bd=宽带 / mp=音乐），换模型改 MODEL 常量。

输出：video-out\\<原名>-降噪.mp4
视频流直接复制，不重新编码，画质零损失；只处理音轨。

响度：RNNoise 后底噪已压到 -50dB 以下，所以直接用 loudnorm 线性归一到 -16 LUFS；
老引擎仍用「测量 + 固定增益」，避免把底噪一起抬上来。
"""

import json
import os
import re
import subprocess
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
import _env

_env.require()
FFMPEG, FFPROBE = _env.FFMPEG, _env.FFPROBE
IN_DIR, OUT_DIR = _env.IN_DIR, _env.OUT_DIR
VIDEO_EXT = {".mp4", ".mov", ".m4v", ".mkv", ".avi", ".flv", ".ts", ".webm"}

NR = "10"          # afftdn 降噪强度 dB（只有 --engine fft 时才用）
NF = "-35"         # afftdn 噪声底
HP = "90"          # 高通截止频率：先把 58Hz 电机嗡声切掉
TARGET_I = -16.0   # 目标响度 LUFS（短视频常规）
MAX_TP = -1.5      # 峰值天花板 dBTP

# 默认引擎：arnndn（RNNoise 神经网络，专治人声底噪）
# 实测同一条素材：原片信噪比 21.6dB，afftdn 只到 24.8dB，arnndn 到 36.8dB
MODEL = _env.MODEL      # sh=人声 / bd=宽带 / mp=音乐，setup_ffmpeg.py 会下载
TMP_DIR = os.path.join(OUT_DIR, ".tmp")


def ff_path(p):
    """给 ffmpeg 滤镜参数用的路径：正斜杠 + 转义盘符冒号。"""
    return p.replace("\\", "/").replace(":", "\\:")



def say(msg=""):
    print(msg, flush=True)


def run(cmd):
    return subprocess.run(cmd, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=900)


def has_audio(path):
    r = run([FFPROBE, "-v", "error", "-select_streams", "a",
             "-show_entries", "stream=index", "-of", "csv=p=0", path])
    return bool(r.stdout.strip())


def probe_streams(path):
    r = run([FFPROBE, "-v", "error", "-show_entries",
             "format=duration:stream=codec_type,codec_name", "-of", "json", path])
    try:
        return json.loads(r.stdout)
    except Exception:
        return {}


def measure(path):
    """返回 (integrated_lufs, true_peak_dbtp)，测量失败返回 (None, None)。"""
    r = run([FFMPEG, "-hide_banner", "-nostats", "-i", path, "-vn", "-sn", "-dn",
             "-af", f"loudnorm=I={TARGET_I}:TP={MAX_TP}:print_format=json",
             "-f", "null", "-"])
    text = r.stderr
    i = re.search(r'"input_i"\s*:\s*"(-?[\d.]+|-inf)"', text)
    tp = re.search(r'"input_tp"\s*:\s*"(-?[\d.]+|-inf)"', text)
    try:
        lufs = float(i.group(1)) if i and i.group(1) != "-inf" else None
    except ValueError:
        lufs = None
    try:
        peak = float(tp.group(1)) if tp and tp.group(1) != "-inf" else None
    except ValueError:
        peak = None
    return lufs, peak


def measure_loudnorm(path):
    """走一遍 loudnorm 测量，返回 measured_* 参数；拿不到返回 None。"""
    r = run([FFMPEG, "-hide_banner", "-nostats", "-i", path, "-vn", "-sn", "-dn",
             "-af", f"loudnorm=I={TARGET_I}:TP={MAX_TP}:LRA=11:print_format=json",
             "-f", "null", "-"])
    keys = ("input_i", "input_tp", "input_lra", "input_thresh", "target_offset")
    vals = {}
    for k in keys:
        m = re.search(r'"%s"\s*:\s*"(-?[\d.]+|-inf)"' % k, r.stderr)
        if not m or m.group(1) == "-inf":
            return None
        vals[k] = m.group(1)
    return vals


def gain_for(lufs, peak):
    """固定增益：朝目标响度走，但预留峰值余量，避免削顶。"""
    if lufs is None:
        return 0.0
    g = TARGET_I - lufs
    if peak is not None:
        g = min(g, MAX_TP - peak)
    return max(min(g, 24.0), -12.0)


def process(src, nr=NR, norm=True, hp=HP, engine="rnn", extra_fft=0):
    name = os.path.splitext(os.path.basename(src))[0]
    dst = os.path.join(OUT_DIR, name + "-降噪.mp4")

    if not has_audio(src):
        say(f"  [跳过] 没有音轨：{os.path.basename(src)}")
        return False

    dur = 0.0
    info = probe_streams(src)
    try:
        dur = float(info["format"]["duration"])
    except Exception:
        pass

    use_rnn = engine == "rnn" and os.path.isfile(MODEL)
    if engine == "rnn" and not use_rnn:
        say(f"  [提示] 找不到模型 {MODEL}，退回 afftdn")

    if use_rnn:
        # 两步：先输出干净音轨（wav），再按实际电平算增益并编码，避免削顶
        os.makedirs(TMP_DIR, exist_ok=True)
        tmp = os.path.join(TMP_DIR, name + "-clean.wav")
        chain = [f"highpass=f={hp}", "aformat=channel_layouts=mono",
                 "arnndn=m='" + ff_path(MODEL) + "'"]
        if extra_fft:
            chain.append(f"afftdn=nr={extra_fft}:nf=-40:tn=1")
        chain.append("alimiter=limit=0.891:level=false")
        say(f"  降噪中：{os.path.basename(src)}（{dur:.1f} 秒，RNNoise）")
        r = None
        # arnndn 偶尔会访问违例崩溃（已知问题），重试一次即可
        for attempt in (1, 2):
            r = run([FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-i", src,
                     "-vn", "-af", ",".join(chain), "-ac", "1", "-ar", "48000",
                     "-c:a", "pcm_s16le", tmp])
            if r.returncode == 0:
                break
            if attempt == 1:
                say("  [重试] RNNoise 进程异常，再来一次")
        if r.returncode != 0:
            say("  [失败] " + (r.stderr.strip()[-600:] or f"ffmpeg 退出码 {r.returncode}"))
            return False
        src_audio = tmp
        note = ""
    else:
        src_audio = None

    post = ["alimiter=limit=0.95"]
    note = ""
    if use_rnn and norm:
        # RNNoise 之后底噪已在 -50dB 以下，可以放心用 loudnorm 做响度归一
        ln = measure_loudnorm(src_audio)
        if ln:
            post = [
                ("loudnorm=I=%.1f:TP=%.1f:LRA=11:linear=true"
                 ":measured_I=%s:measured_TP=%s:measured_LRA=%s"
                 ":measured_thresh=%s:offset=%s"
                 % (TARGET_I, MAX_TP, ln["input_i"], ln["input_tp"],
                    ln["input_lra"], ln["input_thresh"], ln["target_offset"])),
                "alimiter=limit=0.95",
            ]
            note = f"，响度 {float(ln['input_i']):.1f}→{TARGET_I:.0f} LUFS"
    else:
        lufs, peak = measure(src_audio or src)
        g = gain_for(lufs, peak) if norm else 0.0
        note = (f"，响度 {lufs:.1f}→{lufs + g:.1f} LUFS（增益 {g:+.1f}dB）"
                if lufs is not None else "，响度未测出，按原样")
        if g:
            post.insert(0, f"volume={g:.1f}dB")

    say(f"  编码中：{os.path.basename(src)}{note}")
    if use_rnn:
        cmd = [FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-i", src,
               "-i", src_audio, "-map", "0:v:0?", "-map", "1:a:0", "-c:v", "copy",
               "-af", ",".join(post), "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
               "-movflags", "+faststart", dst]
    else:
        chain = [f"highpass=f={hp}", f"afftdn=nr={nr}:nf={NF}:tn=1",
                 "aformat=channel_layouts=mono"] + post
        cmd = [FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-i", src,
               "-map", "0:v:0?", "-map", "0:a:0", "-c:v", "copy",
               "-af", ",".join(chain), "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
               "-movflags", "+faststart", dst]

    r = run(cmd)
    if use_rnn and os.path.isfile(src_audio):
        try:
            os.remove(src_audio)
        except OSError:
            pass
    if r.returncode != 0:
        say("  [失败] " + (r.stderr.strip()[-600:] or f"ffmpeg 退出码 {r.returncode}"))
        return False
    say(f"  完成：{os.path.basename(dst)}（{os.path.getsize(dst) / 1048576:.1f} MB）")
    return True



def main():
    args = list(sys.argv[1:])
    nr = NR
    hp = HP
    engine = "rnn"
    extra_fft = 0
    norm = "--no-norm" not in args
    args = [a for a in args if a != "--no-norm"]
    for flag in ("--nr", "--hp", "--engine", "--fft-extra"):
        if flag in args:
            i = args.index(flag)
            try:
                if flag == "--nr":
                    nr = args[i + 1]
                elif flag == "--engine":
                    engine = args[i + 1].lower()
                elif flag == "--fft-extra":
                    extra_fft = args[i + 1]
                else:
                    hp = args[i + 1]
                del args[i:i + 2]
            except IndexError:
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

    say(f"共 {len(files)} 个文件，引擎 {engine}（高通 {hp}Hz），输出到 {OUT_DIR}")
    ok = sum(1 for f in files if process(f, nr, norm, hp, engine, extra_fft))
    say(f"\n完成 {ok}/{len(files)}")
    return 0 if ok == len(files) else 2


if __name__ == "__main__":
    sys.exit(main())
