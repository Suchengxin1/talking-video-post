#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""体检：这台机器能不能跑这套流水线，缺什么、缺的那样怎么补。

借鉴 ffmpeg-skill 的「doctor」：不抽查某一项，而是把每个能力都探测一遍，
最后按「哪个脚本缺什么」报出来；缺的能力直接给修复命令。

用法：
    python scripts/doctor.py            人看的表
    python scripts/doctor.py --json     机器读（给 AI 或验收脚本用）
    python scripts/doctor.py --contract 文档/入口自检：SKILL.md 提到的脚本都在、都能 -h

退出码：0 = 核心能力齐全（可选件缺了只提醒）；1 = 有核心能力缺失。
"""
import argparse
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)

try:
    import _env
except Exception as _e:  # pragma: no cover
    _env = None
    _env_err = str(_e)
else:
    _env_err = ""

# 每个能力项：key -> (中文名, 缺失时的修复命令)
FIX = {
    "ffmpeg": ("ffmpeg 可执行文件", "python scripts/setup_ffmpeg.py"),
    "ffprobe": ("ffprobe 可执行文件", "python scripts/setup_ffmpeg.py"),
    "libx264": ("编码器 libx264", "换一个带 libx264 的 ffmpeg 构建"),
    "loudnorm": ("滤镜 loudnorm（响度归一）", "换 ffmpeg 完整构建"),
    "subtitles": ("滤镜 subtitles（烧字幕）", "换带 libass 的 ffmpeg 完整构建"),
    "arnndn": ("滤镜 arnndn（RNNoise 降噪）", "换 ffmpeg 完整构建"),
    "blackdetect": ("滤镜 blackdetect（黑帧检查）", "换 ffmpeg 完整构建"),
    "freezedetect": ("滤镜 freezedetect（冻帧检查）", "换 ffmpeg 完整构建"),
    "rnnoise_models": ("RNNoise 模型 sh/bd/mp.rnnn", "python scripts/setup_ffmpeg.py"),
    "numpy": ("numpy", "python -m pip install --target pylibs numpy"),
    "font": ("字幕字体 DouyinSansBold.ttf", "从发布包/交付包取回字体放进 vendor/fonts"),
    "transcribe": ("离线转写模型（可选，自动字幕用）", "python scripts/setup_transcribe.py"),
}

# 脚本 -> 依赖哪些能力（缺任一项即该脚本不可用）
TOOLS = [
    ("cut_silence.py 剪停顿/变速", ["ffmpeg", "ffprobe", "libx264", "loudnorm", "numpy", "rnnoise_models"]),
    ("denoise.py 只降噪", ["ffmpeg", "arnndn", "rnnoise_models", "numpy"]),
    ("captions_cover.py 烧字幕+封面", ["ffmpeg", "ffprobe", "libx264", "subtitles", "loudnorm", "font"]),
    ("measure_audio.py 量响度/信噪比", ["ffmpeg", "numpy"]),
    ("check_media.py 素材体检", ["ffprobe"]),
    ("publish_check.py 发布前体检", ["ffprobe", "ffmpeg", "libx264", "loudnorm"]),
    ("reorder_blocks.py 句子重排", ["ffmpeg", "ffprobe", "numpy"]),
    ("verdict.py 统一验收", ["ffmpeg", "ffprobe", "loudnorm"]),
    ("review.py 本地审片页", ["ffmpeg", "ffprobe"]),
]

# 这些能力是「可选」：缺了只提醒，不算核心缺失
OPTIONAL = {"transcribe", "arnndn", "rnnoise_models", "blackdetect", "freezedetect", "subtitles", "font"}


def which_ff():
    """返回 (ffmpeg, ffprobe) 绝对路径或空串。"""
    ff = (getattr(_env, "FFMPEG", "") if _env else "") or shutil.which("ffmpeg") or ""
    fp = (getattr(_env, "FFPROBE", "") if _env else "") or shutil.which("ffprobe") or ""
    return ff, fp


def run_out(cmd, timeout=20):
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=timeout)
        return r.returncode, r.stdout.decode("utf-8", "replace") + r.stderr.decode("utf-8", "replace")
    except Exception as e:
        return -1, str(e)


def find_rnnoise():
    dirs = []
    if _env:
        dirs.append(os.path.join(getattr(_env, "SKILL_ROOT", ROOT), "vendor", "models"))
        b = getattr(_env, "BIN", "")
        if b:
            dirs.append(os.path.join(os.path.dirname(b), "models"))
    dirs += [os.path.join(ROOT, "vendor", "models"), os.path.join(HERE, "models")]
    for d in dirs:
        if d and all(os.path.isfile(os.path.join(d, m)) and os.path.getsize(os.path.join(d, m)) > 1000
                     for m in ("sh.rnnn", "bd.rnnn", "mp.rnnn")):
            return d
    return ""


def find_font():
    cands = [os.path.join(ROOT, "vendor", "fonts")]
    # make_ass.py 里写死的字体目录（原来的技能指向库里，售卖包指向 vendor）——只读源码取字面量，不导入
    try:
        src = open(os.path.join(HERE, "make_ass.py"), encoding="utf-8").read()
        m = re.search(r'^FONT_DIR\s*=\s*r?["\'](.+?)["\']', src, re.M)
        if m:
            cands.append(m.group(1))
    except Exception:
        pass
    for d in cands:
        p = os.path.join(d, "DouyinSansBold.ttf")
        if os.path.isfile(p):
            return p
    return ""


def has_module(name):
    try:
        return importlib.util.find_spec(name) is not None
    except Exception:
        return False


def check_all():
    ff, fp = which_ff()
    caps = {}

    # ---- 可执行文件 ----
    if ff and os.path.isfile(ff):
        rc, out = run_out([ff, "-version"])
        ver = ""
        m = re.search(r"ffmpeg version\s+(\S+)", out)
        if m:
            ver = m.group(1)
        caps["ffmpeg"] = {"ok": rc == 0, "detail": f"{ff}（{ver}）" if rc == 0 else f"跑不起来：{out[:120]}"}
    else:
        caps["ffmpeg"] = {"ok": False, "detail": "找不到 ffmpeg"}

    if fp and os.path.isfile(fp):
        rc, out = run_out([fp, "-version"])
        caps["ffprobe"] = {"ok": rc == 0, "detail": fp if rc == 0 else f"跑不起来：{out[:120]}"}
    else:
        caps["ffprobe"] = {"ok": False, "detail": "找不到 ffprobe"}

    # ---- ffmpeg 组件（一次列全，再逐个判）----
    enc_text = filt_text = ""
    if caps["ffmpeg"]["ok"]:
        _, enc_text = run_out([ff, "-hide_banner", "-encoders"])
        _, filt_text = run_out([ff, "-hide_banner", "-filters"])
    ff_components = {
        "libx264": lambda: "libx264" in enc_text,
        "loudnorm": lambda: "loudnorm" in filt_text,
        "subtitles": lambda: " subtitles " in filt_text or "\tsubtitles" in filt_text or "subtitles" in filt_text and "ass" in filt_text,
        "arnndn": lambda: "arnndn" in filt_text,
        "blackdetect": lambda: "blackdetect" in filt_text,
        "freezedetect": lambda: "freezedetect" in filt_text,
    }
    for k, fn in ff_components.items():
        ok = bool(caps["ffmpeg"]["ok"] and fn())
        caps[k] = {"ok": ok, "detail": "可用" if ok else ("ffmpeg 没跑起来，量不到" if not caps["ffmpeg"]["ok"] else "ffmpeg 里找不到这个组件")}

    # ---- 模型 / 字体 / python 库 ----
    md = find_rnnoise()
    caps["rnnoise_models"] = {"ok": bool(md), "detail": md or "找不到 sh.rnnn / bd.rnnn / mp.rnnn"}
    fpth = find_font()
    caps["font"] = {"ok": bool(fpth), "detail": fpth or "找不到 DouyinSansBold.ttf"}
    for mod, key in (("numpy", "numpy"),):
        ok = has_module(mod)
        caps[key] = {"ok": ok, "detail": "已装" if ok else "没装"}

    # 离线转写（可选）：模型在 vendor/transcribe 下，或在 _tools/转写 下
    tr = ""
    for cand in (os.path.join(ROOT, "vendor", "transcribe", "models", "sensevoice-onnx"),
                 os.path.join(os.path.dirname(ROOT), "_tools", "转写")):
        if os.path.isdir(cand):
            tr = cand
            break
    caps["transcribe"] = {"ok": bool(tr), "detail": tr or "没找到（只影响自动转写，不影响剪停顿）"}

    # ---- 按脚本汇总 ----
    tools = []
    for name, needs in TOOLS:
        missing = [n for n in needs if not caps.get(n, {}).get("ok")]
        tools.append({"tool": name, "usable": not missing, "missing": missing})

    missing_core = []
    for k, v in caps.items():
        if not v["ok"] and k not in OPTIONAL:
            missing_core.append(k)

    return {"ok": not missing_core, "python": sys.version.split()[0],
            "env_err": _env_err, "checks": caps, "tools": tools}


def print_human(rep):
    print(f"体检 · Python {rep['python']} · 核心能力{'齐全' if rep['ok'] else '有缺失'}")
    if rep.get("env_err"):
        print(f"  （_env 导入失败：{rep['env_err']}）")
    print()
    for k, v in rep["checks"].items():
        mark = "[OK]  " if v["ok"] else ("[可选缺]" if k in OPTIONAL else "[缺]  ")
        print(f"{mark} {FIX.get(k, (k, ''))[0]:<26} {v['detail']}")
    print()
    print("按脚本看能不能跑：")
    for t in rep["tools"]:
        if t["usable"]:
            print(f"  ✓ {t['tool']}")
        else:
            print(f"  ✗ {t['tool']}   缺：{', '.join(t['missing'])}")
    fixes = []
    for k, v in rep["checks"].items():
        if not v["ok"] and k in FIX and FIX[k][1] and FIX[k][1] not in fixes:
            fixes.append(FIX[k][1])
    if fixes:
        print()
        print("要补的话，按顺序跑：")
        for f in fixes:
            print("  " + f)
    print()
    print("结论：" + ("核心能力齐全，可以开剪。" if rep["ok"] else "先把上面的 [缺] 补上，再动片。"))
    return 0 if rep["ok"] else 1


def contract():
    """文档与入口自检：SKILL.md 命令里用到的 scripts/xxx.py 都在；所有脚本语法能过；带 argparse 的 -h 能跑。"""
    skill_md = os.path.join(ROOT, "SKILL.md")
    issues, rows = [], []
    mentioned = set()
    if os.path.isfile(skill_md):
        txt = open(skill_md, encoding="utf-8").read()
        # 只认本 skill 的 scripts/xxx.py；前面紧跟别的目录名（如 talking-video-visual-aid/scripts/…）不算
        mentioned = set(re.findall(r"(?<![A-Za-z0-9_/-])scripts/([A-Za-z0-9_]+\.py)", txt))
        mentioned = {n for n in mentioned if not n.startswith("_")}
    else:
        issues.append("找不到 SKILL.md")

    files = sorted(n for n in os.listdir(HERE) if n.endswith(".py") and not n.startswith("_"))
    for n in sorted(mentioned):
        if n not in files:
            issues.append(f"SKILL.md 的命令用到 scripts/{n}，但 scripts/ 里没有这个文件")
    for n in files:
        p = os.path.join(HERE, n)
        try:
            src = open(p, encoding="utf-8-sig").read()
            compile(src, p, "exec")
        except Exception as e:
            issues.append(f"{n} 语法错误：{e}")
            rows.append((n, "语法错", ""))
            continue
        if n.startswith("setup_") or "ArgumentParser" not in src:
            rows.append((n, "无 -h（位置参数/安装脚本）", ""))
            continue
        env = dict(os.environ, PYTHONIOENCODING="utf-8")
        try:
            r = subprocess.run([sys.executable, p, "-h"], capture_output=True, timeout=20, env=env,
                               stdin=subprocess.DEVNULL, cwd=HERE)
            out = r.stdout.decode("utf-8", "replace") + r.stderr.decode("utf-8", "replace")
            ok = r.returncode == 0 and "usage" in out.lower()
            flags = sorted(set(re.findall(r"--[a-z][a-z0-9-]+", out)))
            rows.append((n, "OK" if ok else f"-h 退出码 {r.returncode}", " ".join(flags)))
            if not ok:
                issues.append(f"{n} 的 -h 跑不起来")
        except Exception as e:
            rows.append((n, f"-h 异常 {e}", ""))
            issues.append(f"{n} 的 -h 异常：{e}")

    print("合同自检（SKILL.md ↔ scripts/）")
    for n, st, flags in rows:
        print(f"  {st:<26} {n}")
        if flags:
            print(f"      {flags[:170]}")
    print()
    if issues:
        print(f"{len(issues)} 处对不上：")
        for i in issues:
            print("  - " + i)
        return 1
    print(f"全部对得上（{len(files)} 个脚本；SKILL.md 命令里用到的 {len(mentioned)} 个都在）。")
    return 0


def main():
    ap = argparse.ArgumentParser(description="体检：环境 + 按脚本汇总可用性")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    ap.add_argument("--contract", action="store_true", help="文档/入口自检")
    a = ap.parse_args()
    if a.contract:
        return contract()
    rep = check_all()
    if a.json:
        print(json.dumps(rep, ensure_ascii=False, indent=2))
        return 0 if rep["ok"] else 1
    return print_human(rep)


if __name__ == "__main__":
    sys.exit(main())
