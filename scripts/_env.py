# -*- coding: utf-8 -*-
"""定位 ffmpeg / 模型 / 工作目录。所有脚本共用。

查找顺序（先到先用）：
  1. 环境变量 FFMPEG_BIN（指向含 ffmpeg.exe 的目录）
  2. <skill>/vendor/ffmpeg/bin     —— setup_ffmpeg.py 默认装这里
  3. 系统 PATH
"""

import os
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL_ROOT = os.path.dirname(HERE)

# 第三方库（numpy）装在 pylibs，不污染系统环境
for _p in (
    os.path.join(SKILL_ROOT, "pylibs"),
    os.path.join(HERE, "pylibs"),
):
    if os.path.isdir(_p) and _p not in sys.path:
        sys.path.insert(0, _p)


def _bins():
    out = []
    env = os.environ.get("FFMPEG_BIN")
    if env:
        out.append(env)
    out.append(os.path.join(SKILL_ROOT, "vendor", "ffmpeg", "bin"))
    return out


def find_ffmpeg():
    exe = "ffmpeg.exe" if os.name == "nt" else "ffmpeg"
    for d in _bins():
        p = os.path.join(d, exe)
        if os.path.isfile(p):
            return d
    w = shutil.which("ffmpeg")
    if w:
        return os.path.dirname(w)
    return None


BIN = find_ffmpeg()
FFMPEG = os.path.join(BIN, "ffmpeg.exe" if os.name == "nt" else "ffmpeg") if BIN else ""
FFPROBE = os.path.join(BIN, "ffprobe.exe" if os.name == "nt" else "ffprobe") if BIN else ""

# 模型目录：优先 skill 自带的，其次 ffmpeg 旁的 models/
MODEL_DIRS = [
    os.path.join(SKILL_ROOT, "vendor", "models"),
    os.path.join(os.path.dirname(BIN), "models") if BIN else "",
]
MODEL = ""
for _d in MODEL_DIRS:
    if _d and os.path.isfile(os.path.join(_d, "sh.rnnn")):
        MODEL = os.path.join(_d, "sh.rnnn")
        break

# 工作目录：默认 skill/work，可用环境变量覆盖
WORK = os.environ.get("TVP_WORK") or os.path.join(SKILL_ROOT, "work")
IN_DIR = os.path.join(WORK, "in")
OUT_DIR = os.path.join(WORK, "out")


def require():
    """检查依赖，缺了就打印可执行的修复指令并退出。"""
    if not FFMPEG:
        print("[缺少 ffmpeg] 运行一次： python scripts/setup_ffmpeg.py")
        print("             （会下载到本 skill 的 vendor\\ffmpeg，不占系统盘其他位置）")
        raise SystemExit(1)
