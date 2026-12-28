# -*- coding: utf-8 -*-
"""成片画面清单检查：读《成片清单.md》，列出还没打钩的项，防止漏画面。

用法：
  python check_package.py --checklist "成片清单.md"
  python check_package.py --checklist "…/成片清单.md" --config "…/cfg.json" --video "…/成片.mp4"

判据：
  1) 文本里所有 `- [ ]` 未勾项；
  2) 表格「状态」列写 `未做` / `待做` / `TODO` 的行；
  3) 可选 --config：chapters 是否从 0 连续覆盖到 duration；cards 数量 2~5；卡与章节时间是否越界；
  4) 可选 --video：ffprobe 时长与 config.duration 是否相差 < 0.3s。
退出码：0 = 全过；1 = 有未完成项；2 = 文件读不到。
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys

OPEN_WORDS = {"未做", "待做", "todo", "TODO", "未完成", ""}
FFPROBE_CANDIDATES = [
    os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                 "vendor", "ffmpeg", "bin", "ffprobe.exe"),
    "ffprobe",
]


def find_ffprobe():
    for c in FFPROBE_CANDIDATES:
        p = shutil.which(c) or (c if os.path.exists(c) else None)
        if p:
            return p
    return None


def parse_checklist(path):
    """返回 (未勾的复选行, 未完成表格行, 已勾数, 已做表格数)。"""
    unchecked, todo_rows, done_checks, done_rows = [], [], 0, 0
    for i, raw in enumerate(open(path, encoding="utf-8"), 1):
        line = raw.rstrip("\n").rstrip()
        if line.lstrip().startswith("- [ ]"):
            unchecked.append((i, line.lstrip()[6:].strip()))
        elif line.lstrip().startswith("- [x]") or line.lstrip().startswith("- [X]"):
            done_checks += 1
        elif line.startswith("|") and not re.match(r"^\|[\s:\-|]+\|$", line):
            cells = [c.strip() for c in line.strip("|").split("|")]
            if len(cells) < 3 or cells[-1] == "状态" or "状态" in cells:
                continue  # 表头
            status = cells[-1]
            if status in OPEN_WORDS:
                todo_rows.append((i, " | ".join(cells)))
            else:
                done_rows += 1
    return unchecked, todo_rows, done_checks, done_rows


def check_config(cfg_path):
    errs, notes = [], []
    cfg = json.load(open(cfg_path, encoding="utf-8"))
    dur = float(cfg.get("duration", 0))
    chs = cfg.get("chapters", [])
    if not chs:
        errs.append("config: chapters 为空（没写章节进度条）")
    else:
        if abs(float(chs[0]["start"])) > 0.01:
            errs.append(f"config: 第一章不从 0 开始（{chs[0]['start']}）")
        for a, b in zip(chs, chs[1:]):
            if abs(float(a["end"]) - float(b["start"])) > 0.05:
                errs.append(f"config: 章节断档 {a['end']} → {b['start']}")
        if abs(float(chs[-1]["end"]) - dur) > 0.05:
            errs.append(f"config: 最后一章 end={chs[-1]['end']} 与 duration={dur} 不一致")
        notes.append(f"config: {len(chs)} 章，覆盖 0 → {chs[-1]['end']}")
    cards = cfg.get("cards", [])
    notes.append(f"config: cards {len(cards)} 张")
    if cards and not (2 <= len(cards) <= 5):
        notes.append(f"提示: cards={len(cards)}，规则是全片 2~5 张（宁少勿多，确认是有意的）")
    for c in cards:
        if float(c["start"]) < 0 or float(c["end"]) > dur + 0.01 or c["end"] <= c["start"]:
            errs.append(f"config: 卡片时间越界 {c.get('title', '')} {c['start']}–{c['end']}")
    cut = cfg.get("cutaways", [])
    if cut:
        notes.append(f"config: cutaways {len(cut)} 段")
    return errs, notes


def check_video(video_path, cfg_path):
    errs, notes = [], []
    fp = find_ffprobe()
    if not fp:
        notes.append("视频: 找不到 ffprobe，跳过时长核对")
        return errs, notes
    if not os.path.exists(video_path):
        errs.append(f"视频: 文件不存在 {video_path}")
        return errs, notes
    r = subprocess.run([fp, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", video_path],
                       capture_output=True, text=True)
    try:
        vd = float(r.stdout.strip())
    except Exception:
        notes.append("视频: 读不到时长，跳过")
        return errs, notes
    notes.append(f"视频: {vd:.2f}s")
    if cfg_path:
        cd = float(json.load(open(cfg_path, encoding="utf-8")).get("duration", 0))
        if cd and abs(vd - cd) > 0.3:
            errs.append(f"视频时长 {vd:.2f}s 与 config.duration {cd:.2f}s 相差超过 0.3s")
    return errs, notes


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--checklist", required=True)
    ap.add_argument("--config", default="")
    ap.add_argument("--video", default="")
    ap.add_argument("--allow-open", action="store_true", help="有未完成项也返回 0（看进度时用）")
    a = ap.parse_args()
    if not os.path.exists(a.checklist):
        print(f"读不到清单: {a.checklist}")
        return 2
    unchecked, todo_rows, done_checks, done_rows = parse_checklist(a.checklist)
    print(f"清单: {os.path.basename(a.checklist)}　已勾 {done_checks} / 表格已做 {done_rows}")
    errs, notes = [], []
    if a.config:
        e, n = check_config(a.config)
        errs += e; notes += n
    if a.video:
        e, n = check_video(a.video, a.config)
        errs += e; notes += n
    for n in notes:
        print("  ·", n)
    for e in errs:
        print("  ✗", e)
    if unchecked:
        print(f"\n未勾的清单项（{len(unchecked)}）：")
        for i, t in unchecked:
            print(f"  L{i}  ☐ {t}")
    if todo_rows:
        print(f"\n未做的表格行（{len(todo_rows)}）：")
        for i, t in todo_rows:
            print(f"  L{i}  ✗ {t}")
    open_n = len(unchecked) + len(todo_rows) + len(errs)
    if open_n == 0:
        print("\n全部完成 ✓")
        return 0
    print(f"\n还有 {open_n} 项没完成")
    return 0 if a.allow_open else 1


if __name__ == "__main__":
    sys.exit(main())
