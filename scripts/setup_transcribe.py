#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""一条命令装好离线转写环境：独立 venv（sherpa-onnx）+ 三个模型文件。

用法（用你电脑上那个能跑 python 的解释器）：
    python scripts/setup_transcribe.py

它做三件事，全部装在脚本包里面（<T> = talking-video-post 文件夹）：
  1. 建 venv           <T>/vendor/transcribe/venv        （pip install sherpa-onnx）
  2. 下模型文件        <T>/vendor/transcribe/models/sensevoice-onnx/{model.int8.onnx,tokens.txt}
                        （silero_vad.onnx 已随脚本包带，包里那份在就不用下）
  3. 自检：venv 里 import sherpa_onnx、三个文件在不在、大小对不对

不下整包（官方 tar 1.05GB，里面还带 fp32 模型和测试音频）：只取必需的文件，约 240MB。
镜像优先 hf-mirror（国内直连），失败回退 huggingface.co；silero_vad 从 GitHub release 取。
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
TOP = os.path.dirname(HERE)
VENDOR = os.path.join(TOP, "vendor", "transcribe")
VENV = os.path.join(VENDOR, "venv")
MODELS = os.path.join(VENDOR, "models")

# (目标路径, 可接受的字节数, [镜像地址...])；silero 有两版：包内自带 1807522，GitHub 现版 643854
FILES = [
    (os.path.join(MODELS, "sensevoice-onnx", "model.int8.onnx"), (239233841,), [
        "https://hf-mirror.com/csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17/resolve/main/model.int8.onnx",
        "https://huggingface.co/csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17/resolve/main/model.int8.onnx",
    ]),
    (os.path.join(MODELS, "sensevoice-onnx", "tokens.txt"), (315894,), [
        "https://hf-mirror.com/csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17/resolve/main/tokens.txt",
        "https://huggingface.co/csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17/resolve/main/tokens.txt",
    ]),
    (os.path.join(MODELS, "silero", "silero_vad.onnx"), (1807522, 643854), [
        "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/silero_vad.onnx",
    ]),
]

PIP_INDEXES = [
    None,  # 默认源
    "https://pypi.tuna.tsinghua.edu.cn/simple",
    "https://mirrors.aliyun.com/pypi/simple",
]


def log(m):
    print(m, flush=True)


def venv_python():
    if os.name == "nt":
        return os.path.join(VENV, "Scripts", "python.exe")
    return os.path.join(VENV, "bin", "python")


def step_venv():
    if not os.path.isfile(venv_python()):
        log("[1/3] 建独立 venv：%s" % VENV)
        os.makedirs(VENDOR, exist_ok=True)
        subprocess.run([sys.executable, "-m", "venv", VENV], check=True)
    else:
        log("[1/3] venv 已存在：%s" % VENV)

    py = venv_python()
    # 已经装过就跳过
    r = subprocess.run([py, "-c", "import sherpa_onnx;print(sherpa_onnx.__version__)"],
                       capture_output=True, text=True)
    if r.returncode == 0:
        log("      sherpa_onnx 已在：%s" % r.stdout.strip())
        return
    log("      装 sherpa-onnx（pip）……")
    last = ""
    for idx in PIP_INDEXES:
        cmd = [py, "-m", "pip", "install", "-q", "sherpa-onnx==2.0.3"]
        if idx:
            cmd += ["-i", idx, "--trusted-host", idx.split("//")[1].split("/")[0]]
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode == 0:
            log("      ok（源：%s）" % (idx or "pypi 默认"))
            break
        last = (r.stderr or r.stdout)[-400:]
    else:
        # 固定版本装不上就退到最新
        cmd = [py, "-m", "pip", "install", "-q", "sherpa-onnx"]
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode != 0:
            raise SystemExit("装 sherpa-onnx 失败：\n" + last + "\n" + (r.stderr or "")[-400:])
        log("      固定版本 2.0.3 装不上，改装了最新版")


def human(n):
    return "%.1f MB" % (n / 1048576.0)


def download(url, dst, expect):
    tmp = dst + ".part"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=60) as r, open(tmp, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        got = 0
        while True:
            buf = r.read(1024 * 256)
            if not buf:
                break
            f.write(buf)
            got += len(buf)
            if total and got % (1024 * 1024 * 16) < 1024 * 256:
                log("        %s / %s  (%.0fs)" % (human(got), human(total), time.time() - t0))
    got = os.path.getsize(tmp)
    if expect and got not in expect:
        os.remove(tmp)
        raise IOError("大小不对：拿到 %d，应为 %s" % (got, "/".join(str(x) for x in expect)))
    os.replace(tmp, dst)


def step_models():
    for dst, size, urls in FILES:
        name = os.path.basename(dst)
        if os.path.isfile(dst) and os.path.getsize(dst) in size:
            log("[2/3] 已有 %s（%s）" % (name, human(os.path.getsize(dst))))
            continue
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        ok = False
        err = ""
        for u in urls:
            log("[2/3] 下 %s（%s）← %s" % (name, human(size[0]), u.split("/")[2]))
            try:
                download(u, dst, size)
                ok = True
                break
            except Exception as e:  # noqa: BLE001
                err = str(e)
                log("      失败：%s，换下一个源" % err)
        if not ok:
            raise SystemExit("下 %s 失败：%s\n可以手动下载放到 %s（大小应为 %s 字节）"
                             % (name, err, dst, "/".join(str(x) for x in size)))


def step_check():
    log("[3/3] 自检")
    py = venv_python()
    r = subprocess.run([py, "-c", "import sherpa_onnx;print(getattr(sherpa_onnx,'__version__','?'))"],
                       capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit("venv 里 import sherpa_onnx 失败：" + (r.stderr or "")[-300:])
    log("      python : %s" % py)
    log("      sherpa_onnx : %s" % r.stdout.strip())
    for dst, size, _ in FILES:
        if not os.path.isfile(dst) or os.path.getsize(dst) not in size:
            raise SystemExit("模型文件不对：" + dst)
        log("      %s : %s" % (os.path.relpath(dst, TOP), human(os.path.getsize(dst))))
    log("")
    log("装好了。以后转写用这个 python 跑：")
    log('  "%s" "%s" 你的片子.mp4 --out 输出目录' % (py, os.path.join(TOP, "转写", "transcribe.py")))


def main():
    log("talking-video-post 转写环境安装（装在脚本包自己里面，不装系统）")
    log("脚本包位置：%s" % TOP)
    step_venv()
    step_models()
    step_check()


if __name__ == "__main__":
    main()
