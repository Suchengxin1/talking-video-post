#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""本地审片页：一个 HTML 看到成片的关键帧 + 字幕 + 章节 + 验收结果，点一句字幕就写意见。

借鉴 ffmpeg-skill 的 review 页，但更小：
  - 单文件 HTML（图片内嵌 base64，不发任何网络请求、不上传）
  - 每张关键帧画上抖音安全区：左右各 160px（1080 基准）会被裁/被 UI 挡，底部 16.7% 留给字幕
  - 字幕列表带编号，点「改这句」就把「第N句（时间）「原文」→ 改成：」追加进底下的意见框
  - 如果旁边的 <视频名>.verdict.json 在（verdict.py 产的），头部直接显示过没过

用法：
    python scripts/review.py 成片.mp4
    python scripts/review.py 成片.mp4 --srt 成片.srt --config cfg_成片.json --shots 8
    python scripts/review.py 成片.mp4 --src 原片.mp4      # 文件名不叫「成片」时补一张原片对照帧

产物：默认 <视频名>-审片页.html，和视频同目录。退出码 0。
"""
import argparse
import base64
import html
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)

FFMPEG = FFPROBE = ""
try:
    import _env
    FFMPEG = getattr(_env, "FFMPEG", "") or ""
    FFPROBE = getattr(_env, "FFPROBE", "") or ""
except Exception:
    pass
if not FFMPEG or not os.path.isfile(FFMPEG):
    FFMPEG = shutil.which("ffmpeg") or ""
if not FFPROBE or not os.path.isfile(FFPROBE):
    FFPROBE = shutil.which("ffprobe") or ""

IMG_W = 250  # 缩略图宽（250×444，紧贴 9:16）


def dur_of(path):
    try:
        r = subprocess.run([FFPROBE, "-v", "error", "-show_entries", "format=duration",
                            "-of", "default=nw=1:nk=1", path], capture_output=True, timeout=30)
        return float(r.stdout.decode().strip())
    except Exception:
        return 0.0


def grab(video, t, out_jpg):
    cmd = [FFMPEG, "-hide_banner", "-loglevel", "error", "-ss", "%.3f" % t, "-i", video,
           "-frames:v", "1", "-vf", "scale=%d:-2" % IMG_W, "-q:v", "6", "-y", out_jpg]
    r = subprocess.run(cmd, capture_output=True, timeout=60)
    return r.returncode == 0 and os.path.isfile(out_jpg)


def b64(jpg):
    with open(jpg, "rb") as f:
        return "data:image/jpeg;base64," + base64.b64encode(f.read()).decode()


def parse_srt(path):
    txt = open(path, encoding="utf-8-sig", errors="ignore").read().replace("\r\n", "\n")
    out = []
    for blk in re.split(r"\n\s*\n", txt.strip()):
        lines = blk.strip().split("\n")
        if len(lines) >= 3 and lines[0].strip().isdigit():
            head, body = lines[1], "<br>".join(lines[2:])
            st = head.split("-->")[0].strip()
            m = re.match(r"(\d+):(\d+):(\d+)", st)
            mm = "%s:%s" % (m.group(2), m.group(3)) if m else st[:5]
            out.append((mm, body))
        elif len(lines) >= 2 and "-->" in lines[0]:
            head, body = lines[0], "<br>".join(lines[1:])
            st = head.split("-->")[0].strip()
            m = re.match(r"(\d+):(\d+):(\d+)", st)
            mm = "%s:%s" % (m.group(2), m.group(3)) if m else st[:5]
            out.append((mm, body))
    return out


CSS = """
*{box-sizing:border-box}body{margin:0;font:14px/1.6 -apple-system,"Microsoft YaHei",sans-serif;background:#0f1115;color:#e8e8e8}
.wrap{max-width:1120px;margin:0 auto;padding:22px 18px 60px}
h1{font-size:19px;margin:0 0 4px}h2{font-size:15px;margin:30px 0 10px;color:#ffd24a}
.meta{color:#9aa0a6;font-size:12.5px}
.badge{display:inline-block;margin-left:8px;padding:1px 9px;border-radius:10px;font-size:12px;font-weight:700}
.ok{background:#123d23;color:#6ee79a}.bad{background:#4a1c1c;color:#ff8b8b}
table.v{border-collapse:collapse;width:100%;margin-top:8px;font-size:12.5px}
table.v td,table.v th{border-bottom:1px solid #23262e;padding:4px 8px;text-align:left}
.PASS{color:#6ee79a}.WARN{color:#ffd24a}.FAIL{color:#ff8b8b}.NOT_MEASURED{color:#ff8b8b}
.shots{display:flex;flex-wrap:wrap;gap:14px}
.shot{width:250px}.frame{position:relative;width:250px;overflow:hidden;border-radius:6px;background:#000}
.frame img{display:block;width:100%}
.frame .m{position:absolute;top:0;bottom:0;background:rgba(255,60,60,.22);border-left:1px dashed rgba(255,90,90,.75);border-right:1px dashed rgba(255,90,90,.75)}
.frame .l{left:0;width:14.8%}.frame .r{right:0;width:14.8%}
.frame .b{position:absolute;left:0;right:0;bottom:0;height:16.7%;background:rgba(60,140,255,.18);border-top:1px dashed rgba(110,170,255,.7);color:#cfe4ff;font-size:10px;padding:2px 4px}
.shot .t{font-size:11.5px;color:#9aa0a6;margin-top:3px}
.legend{font-size:12px;color:#9aa0a6;margin:6px 0 12px}
.subs{list-style:none;padding:0;margin:0;columns:2;column-gap:28px}
.subs li{break-inside:avoid;border-bottom:1px solid #1d2028;padding:6px 0;font-size:13px}
.subs .no{color:#8b93a1;font-size:11.5px;margin-right:5px}
.subs button{margin-left:6px;background:#232733;color:#9fd0ff;border:1px solid #343b4b;border-radius:4px;font-size:11px;padding:0 5px;cursor:pointer}
.subs button:hover{background:#2d3343}
.chap li{margin:2px 0}
textarea{width:100%;min-height:110px;background:#161a22;color:#e8e8e8;border:1px solid #2a2f3c;border-radius:6px;padding:8px;font:13px/1.6 inherit}
.btnrow{margin-top:8px}
.btnrow button{background:#ffd24a;color:#1a1a1a;border:0;border-radius:5px;padding:6px 14px;font-weight:700;cursor:pointer}
#toast{position:fixed;left:50%;bottom:26px;transform:translateX(-50%);background:#2a3140;color:#fff;padding:6px 16px;border-radius:16px;font-size:12.5px;opacity:0;transition:.2s}
#toast.on{opacity:1}
"""

JS = """
function toast(t){var e=document.getElementById('toast');e.textContent=t;e.classList.add('on');setTimeout(function(){e.classList.remove('on')},1200)}
function addNote(el){var i=el.dataset.i,t=el.dataset.t,txt=el.dataset.txt;var box=document.getElementById('notes');
var line='第'+i+'句（'+t+'）「'+txt+'」→ 改成：';if(box.value.indexOf(line)<0){box.value+=(box.value?'\\n':'')+line}box.focus();toast('已追加：第'+i+'句')}
function copyAll(){var b=document.getElementById('notes');b.select();var ok=false;try{ok=document.execCommand('copy')}catch(e){}
if(navigator.clipboard){navigator.clipboard.writeText(b.value).then(function(){toast('意见已复制')},function(){toast(ok?'意见已复制':'请手动 Ctrl+C')})}else{toast(ok?'意见已复制':'请手动 Ctrl+C')}}
"""


def build(video, srt=None, config=None, shots=8, src=None, out=None):
    if not FFMPEG or not FFPROBE:
        print("找不到 ffmpeg/ffprobe；先跑 python scripts/doctor.py")
        return 2
    dur = dur_of(video)
    stem = os.path.splitext(video)[0]
    if not srt:
        cand = stem + ".srt"
        srt = cand if os.path.isfile(cand) else None
    verdict = None
    vp = stem + ".verdict.json"
    if os.path.isfile(vp):
        try:
            verdict = json.load(open(vp, encoding="utf-8"))
        except Exception:
            verdict = None
    chapters = []
    if config and os.path.isfile(config):
        try:
            cfg = json.load(open(config, encoding="utf-8"))
            chapters = cfg.get("chapters") or []
        except Exception:
            pass

    tmp = tempfile.mkdtemp(prefix="tvp_review_")
    try:
        times = [dur * (i + 0.5) / shots for i in range(shots)] if dur > 0 else [1.0]
        shots_html = []
        for i, t in enumerate(times):
            jp = os.path.join(tmp, "s%02d.jpg" % i)
            if not grab(video, t, jp):
                continue
            chap = ""
            for c in chapters:
                try:
                    if float(c.get("start", -1)) <= t < float(c.get("end", 1e9)):
                        chap = " · " + html.escape(str(c.get("title", "")))
                except Exception:
                    pass
            shots_html.append(
                '<div class="shot"><div class="frame"><img src="%s"><div class="m l"></div><div class="m r"></div>'
                '<div class="b">字幕安全区</div></div><div class="t">%s%s</div></div>'
                % (b64(jp), "%02d:%02d" % (int(t) // 60, int(t) % 60), chap))
        src_html = ""
        if src and os.path.isfile(src):
            jp = os.path.join(tmp, "src.jpg")
            if grab(src, min(2.0, dur_of(src) / 2), jp):
                src_html = ('<h2>原片（未剪）</h2><div class="shots"><div class="shot"><div class="frame">'
                            '<img src="%s"></div><div class="t">%s</div></div></div>' % (b64(jp), html.escape(os.path.basename(src))))

        v_html = ""
        if verdict:
            badge = ('<span class="badge ok">验收通过</span>' if verdict.get("ok")
                     else '<span class="badge bad">验收不通过</span>')
            rows = "".join(
                '<tr><td class="%s">%s</td><td>%s</td><td>%s</td><td>%s</td></tr>'
                % (r.get("status"), r.get("status"), html.escape(r.get("name", "")),
                   html.escape(str(r.get("measured", ""))), html.escape(str(r.get("expect", ""))))
                for r in verdict.get("rows", []))
            v_html = ('<h2>验收（verdict.json）%s</h2><table class="v"><tr><th>状态</th><th>项</th><th>量到</th><th>要求</th></tr>%s</table>'
                      % (badge, rows))
        else:
            v_html = '<h2>验收</h2><div class="legend">旁边没有 .verdict.json；先跑 python scripts/verdict.py。</div>'

        subs = parse_srt(srt) if srt and os.path.isfile(srt) else []
        if subs:
            lis = []
            for i, (t, body) in enumerate(subs, 1):
                plain = re.sub(r"<[^>]+>", " ", body).replace('"', "&quot;")
                lis.append('<li><span class="no">%02d · %s</span>%s<button data-i="%d" data-t="%s" data-txt="%s" onclick="addNote(this)">改这句</button></li>'
                           % (i, t, body, i, t, plain))
            subs_html = ('<h2>字幕（%d 句）· 点「改这句」写意见</h2><ul class="subs">%s</ul>'
                         '<h2>审片意见（改完点复制，贴回给 AI）</h2><textarea id="notes" placeholder="点上面某句的「改这句」，这里会追加一行；也可以直接写。"></textarea>'
                         '<div class="btnrow"><button onclick="copyAll()">复制全部意见</button></div>' % (len(subs), "".join(lis)))
        else:
            subs_html = '<h2>字幕</h2><div class="legend">没找到 .srt（用 --srt 指定）。</div>'

        chap_html = ""
        if chapters:
            items = "".join('<li>%02d:%02d–%02d:%02d　%s</li>' % (
                int(float(c.get("start", 0))) // 60, int(float(c.get("start", 0))) % 60,
                int(float(c.get("end", 0))) // 60, int(float(c.get("end", 0))) % 60,
                html.escape(str(c.get("title", "")))) for c in chapters)
            chap_html = '<h2>章节（%d 段）</h2><ul class="chap">%s</ul>' % (len(chapters), items)

        page = (
            '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><title>审片 · %s</title>'
            '<style>%s</style></head><body><div class="wrap">'
            '<h1>审片 · %s</h1><div class="meta">%s · %s 秒 · %.1f MB · 生成于 %s</div>'
            '%s'
            '<h2>关键帧（%d 张）</h2><div class="legend">红=左右各 160px 不单放元素（手机竖屏会裁掉/被挡）；蓝=底部 16.7%% 留给字幕。每张等间隔取。</div>'
            '<div class="shots">%s</div>%s%s%s'
            '<div id="toast"></div></div><script>%s</script></body></html>'
        ) % (html.escape(os.path.basename(video)), CSS, html.escape(os.path.basename(video)),
             html.escape(os.path.dirname(video)), int(dur), os.path.getsize(video) / 1048576.0,
             __import__("datetime").datetime.now().strftime("%Y-%m-%d %H:%M"), v_html,
             len(shots_html), "".join(shots_html), src_html, chap_html, subs_html, JS)
        outp = out or (stem + "-审片页.html")
        with open(outp, "w", encoding="utf-8") as f:
            f.write(page)
        print("审片页 -> %s  （%d 帧 / %d 句字幕 / %d 章）" % (outp, len(shots_html), len(subs), len(chapters)))
        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main():
    ap = argparse.ArgumentParser(description="生成本地审片页（单文件 HTML，不上传）")
    ap.add_argument("video")
    ap.add_argument("--srt", help="字幕文件；默认找同名 .srt")
    ap.add_argument("--config", help="成片配置 json（章节列表）")
    ap.add_argument("--shots", type=int, default=8, help="关键帧张数，默认 8")
    ap.add_argument("--src", help="原片（可选，加一张对照）")
    ap.add_argument("--out", help="输出 html，默认 <视频名>-审片页.html")
    a = ap.parse_args()
    if not os.path.isfile(a.video):
        print("找不到视频：" + a.video)
        return 2
    return build(a.video, srt=a.srt, config=a.config, shots=a.shots, src=a.src, out=a.out)


if __name__ == "__main__":
    sys.exit(main())
