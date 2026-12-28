# -*- coding: utf-8 -*-
"""一次性准备：下载 ffmpeg 和 RNNoise 模型到本 skill 的 vendor\\ 目录。

用法：
    python scripts/setup_ffmpeg.py              装到 skill/vendor
    python scripts/setup_ffmpeg.py --dir D:\\ai  装到指定目录下的 vendor

装完可以删掉这个进程产生的 zip 临时文件，脚本会自己清理。
"""

import argparse
import os
import shutil
import sys
import tempfile
import urllib.request
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)

FFMPEG_URL = "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"
MODELS = ["sh.rnnn", "bd.rnnn", "mp.rnnn"]
MODEL_URL = "https://raw.githubusercontent.com/richardpl/arnndn-models/master/{}"


def say(m=""):
    print(m, flush=True)


def download(url, dst):
    say(f"  下载 {os.path.basename(dst)} …")
    with urllib.request.urlopen(url, timeout=60) as r, open(dst, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        got = 0
        while True:
            buf = r.read(1 << 20)
            if not buf:
                break
            f.write(buf)
            got += len(buf)
            if total:
                say(f"\r    {got / 1048576:.1f}/{total / 1048576:.1f} MB", )
    say("")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default=ROOT, help="vendor 目录的父级，默认 skill 根目录")
    a = ap.parse_args()

    vendor = os.path.join(a.dir, "vendor")
    bin_dir = os.path.join(vendor, "ffmpeg", "bin")
    model_dir = os.path.join(vendor, "models")
    os.makedirs(bin_dir, exist_ok=True)
    os.makedirs(model_dir, exist_ok=True)

    exe = os.path.join(bin_dir, "ffmpeg.exe")
    if os.path.isfile(exe):
        say(f"ffmpeg 已存在：{exe}")
    else:
        tmp = os.path.join(tempfile.gettempdir(), "ffmpeg-essentials.zip")
        try:
            download(FFMPEG_URL, tmp)
        except Exception as ex:
            say(f"[失败] 下载出错：{ex}")
            say("可以手动下载后解压，把 bin 里的 ffmpeg.exe / ffprobe.exe 放到：" + bin_dir)
            return 1
        say("  解压 …")
        with zipfile.ZipFile(tmp) as z:
            for n in z.namelist():
                parts = n.split("/")
                if len(parts) >= 3 and parts[1] == "bin" and parts[2]:
                    with z.open(n) as src, open(os.path.join(bin_dir, parts[2]), "wb") as dst:
                        shutil.copyfileobj(src, dst)
        os.remove(tmp)

    for m in MODELS:
        p = os.path.join(model_dir, m)
        if os.path.isfile(p) and os.path.getsize(p) > 100000:
            say(f"模型已存在：{m}")
            continue
        try:
            download(MODEL_URL.format(m), p)
        except Exception as ex:
            say(f"[警告] {m} 下载失败：{ex}（不影响剪停顿，只影响降噪效果）")

    say("")
    say(f"ffmpeg ：{bin_dir}")
    say(f"模型   ：{model_dir}")
    say("用 --dry 跑一条视频验证：python scripts/cut_silence.py 你的视频.mp4 --dry")
    return 0


if __name__ == "__main__":
    sys.exit(main())
