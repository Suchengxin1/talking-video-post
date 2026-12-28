# -*- coding: utf-8 -*-
"""量一段音轨：响度、峰值、噪声底、人声电平、信噪比。用法：python measure_audio.py 文件"""

import json
import os
import re
import subprocess
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)

import _env

_env.require()
import numpy as np

FF = _env.FFMPEG
SR = 16000


def decode(path):
    r = subprocess.run([FF, "-hide_banner", "-loglevel", "error", "-i", path,
                        "-vn", "-ac", "1", "-ar", str(SR), "-f", "f32le", "-"],
                       capture_output=True)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.decode("utf-8", "replace")[-400:])
    return np.frombuffer(r.stdout, dtype=np.float32)


def loudness(path):
    r = subprocess.run([FF, "-hide_banner", "-nostats", "-i", path, "-vn", "-sn", "-dn",
                        "-af", "loudnorm=I=-16:TP=-1:print_format=json", "-f", "null", "-"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    i = re.search(r'"input_i"\s*:\s*"(-?[\d.]+|-inf)"', r.stderr)
    tp = re.search(r'"input_tp"\s*:\s*"(-?[\d.]+|-inf)"', r.stderr)
    f = lambda m: None if (not m or m.group(1) == "-inf") else float(m.group(1))
    return f(i), f(tp)


def metrics(path):
    a = decode(path)
    if a.size == 0:
        raise RuntimeError("没有可解的音频")
    win = int(SR * 0.025)
    hop = int(SR * 0.010)
    if a.size < win:
        win = hop = a.size
    n = 1 + max(0, (a.size - win) // hop)
    idx = np.arange(win)[None, :] + hop * np.arange(n)[:, None]
    frames = a[idx]
    rms = np.sqrt(np.mean(frames.astype(np.float64) ** 2, axis=1) + 1e-12)
    db = 20 * np.log10(rms)
    db = db[np.isfinite(db)]
    i, tp = loudness(path)
    return {
        "秒": round(a.size / SR, 2),
        "响度LUFS": i,
        "真峰值dBTP": tp,
        "噪声底p05": round(float(np.percentile(db, 5)), 1),
        "中位p50": round(float(np.percentile(db, 50)), 1),
        "人声p95": round(float(np.percentile(db, 95)), 1),
        "信噪比": round(float(np.percentile(db, 95) - np.percentile(db, 5)), 1),
    }


if __name__ == "__main__":
    print(json.dumps(metrics(sys.argv[1]), ensure_ascii=False))
