# talking-video-post · 口播视频后期流水线

**v1.5 公开版 · Windows · 全程本地跑，不联网（首次装环境除外）· 不花一分钱**

> **第一次用？** 先看 [《先读我-给你的AI.md》](./先读我-给你的AI.md)：把这个文件夹的路径丢给你的 AI 助手，让它照着装、照着跑，你不用背命令。

一段口播原片丢进来，两条命令做完：**先剪停顿 → 变速 → 降噪 → 响度归一；再烧字幕 → 出封面**。
不用开剪映会员，不用手工拖时间轴，处理完还能用数字说话（响度、峰值、编码、音频信噪比）。

---

## 它能干什么

| 你遇到的 | 它怎么处理 |
|---|---|
| 说话前前后后空档太多，一条 2 分钟拖成 3 分钟 | 自动剪掉句间停顿（默认 0.45 秒以上的空档） |
| 语速偏慢、听着发困 | 保音调提速（默认 1.1 倍，可调 1.1~1.2） |
| 风扇声、电流声、房间回音、底噪 | RNNoise 降噪 + 响度归一到 −16 LUFS |
| 字幕样式不统一、关键词不突出 | 抖音口播样式：白字 + 关键词黄 + 黑描边，一行不超过 10 字 |
| 封面每次手调、字体找不到 | 从原片前 5 秒挑一帧，自动出 1080×1440 封面（左上 Day N + 黄色主标题） |
| 抖音上传提示「检测不到视频」 | 发布前体检脚本，专抓 moov 位置 / 编码 / 帧率 / 响度 |

---

## 仓库里有什么

```
talking-video-post/
├─ 先读我-给你的AI.md       给 AI 助手看的上手说明（第一次先读这份）
├─ SKILL.md                 给 AI 助手看的操作说明（也是完整规则：何时用、参数、判据）
├─ README.md                你正在看的这份
├─ LICENSE.md               授权说明
├─ CHANGELOG.md             版本记录
├─ scripts/                 全部脚本（剪停顿 / 降噪 / 变速 / 字幕 / 封面 / 体检 / 重排）
├─ references/              阈值、踩过的坑、字幕封面规格、成片清单模板
├─ 转写/transcribe.py       离线语音转写（sherpa-onnx + SenseVoice，不联网）
└─ vendor/                  字幕字体、断句模型（首次安装脚本会把 ffmpeg 和转写模型也放这里）
```

## 环境要求

- Windows 10 / 11（封面截图用系统自带的 Edge）
- Python 3.9 以上（建议 3.10+），命令行能跑 `python`
- 首次安装会下载：ffmpeg 约 100 MB、转写模型约 240 MB，**全部放在包内 vendor 目录**，不污染系统

## 安装（三步，只做一次）

先把仓库拿到本地（二选一）：

```bash
git clone https://github.com/Suchengxin1/talking-video-post.git
```

或者在仓库页点 **Code → Download ZIP**，解压出 `talking-video-post` 文件夹。

不想用 git 也行，**最新版直链**永远指向 main 最新：`https://github.com/Suchengxin1/talking-video-post/archive/refs/heads/main.zip`
（解压出来文件夹叫 `talking-video-post-main`，**改回 `talking-video-post`**）。

然后在 `talking-video-post` 文件夹里：

```bat
:: 1) 装 ffmpeg 到包内
python scripts\setup_ffmpeg.py

:: 2) 装离线转写环境（独立 venv + 模型；不用字幕/封面可以跳过）
python scripts\setup_transcribe.py

:: 3) （可选）测音频缺 numpy 时
python -m pip install --target pylibs numpy
```

也可以把整个 `talking-video-post` 文件夹放进你的 AI 助手的 skills 目录
（例如 WorkBuddy：`%USERPROFILE%\.workbuddy\skills\`），之后直接对它说「帮我把这段口播剪一下、加字幕出封面」。

## 最常用的一条命令

```bat
python scripts\cut_silence.py "原片.mp4" --with-denoise --speed 1.1
```

先看数据、不出片：

```bat
python scripts\cut_silence.py "原片.mp4" --dry
```

剪完直接烧字幕 + 出封面：

```bat
python scripts\captions_cover.py "剪好的成片.mp4" --day 62 --title "你的标题" --cover-source "原片.mp4" --time 3.2
```

- `--day` 是封面左上角的编号（Day 62），`--title` 是主标题（`|` 手动换行）
- `--time` 是抽第几秒的帧；配 `--cover-source "原片.mp4"` 从原片前 5 秒里挑「人端正、没在说话」的一帧（不传就用成片本身）
- 没给 `--srt` 会先自动转写；想字幕准，先出断句稿（一行一条、`|` 换行、`**词**` 标黄、每行 ≤10 字），用 `--seg 断句稿.txt` 传进去
- 产物：`<原名>-字幕版.mp4` + `<原名>-封面.jpg`，落在视频同目录

## 其它能力

| 想做的事 | 命令 |
|---|---|
| 素材体检（是不是被微信/网盘压过） | `python scripts\check_media.py "视频.mp4"` |
| 只降噪不动时间轴 | `python scripts\denoise.py "视频.mp4"` |
| 句子级删句（口误、重复起头、残句） | 转写后在 `cut_ranges.py` 填保留区间 |
| 整句搬家换结构（结果前置、预告收尾） | `python scripts\reorder_blocks.py "原片.mp4" --srt "原片.srt" --table` |
| 发布前体检（抖音「检测不到视频」） | `python scripts\publish_check.py "成片.mp4"` |
| 量响度/信噪比/峰值 | `python scripts\measure_audio.py "成片.mp4"` |
| 开工前体检（缺什么、怎么补） | `python scripts\doctor.py` |
| 交付前统一验收（出 verdict.json） | `python scripts\verdict.py "成片.mp4" --expect-duration 129.4 --size 1080x1920` |
| 生成本地审片页（点字幕写意见） | `python scripts\review.py "成片.mp4" --srt "成片.srt"` |

每个参数的含义、合格线、踩过的坑都在 `SKILL.md` 与 `references/` 里，照抄即可。

## 常见问题

- **抖音上传提示检测不到视频**：九成是没开 faststart，跑 `publish_check.py` 看；修：
  `ffmpeg -i 原片.mp4 -c copy -movflags +faststart 修复.mp4`
- **录完直接微信发我，还能救吗**：先 `check_media.py`，被压过的素材底噪和人声粘在一起，降噪救不完，回头找原始文件。
- **字幕个别字不对**：机器转写同音字难免，出断句稿人工改一遍再烧；`**词**` 包起来会变黄。
- **封面标题**：脚本只负责出图，标题文案自己确认。
- **本包不含**：画面包装（缩窗、辅助卡片、章节进度条）——那是配套包 **`talking-video-visual-aid`**（https://github.com/Suchengxin1/talking-video-visual-aid ，与本包放同级目录）；违禁词消音也不在本包。

## 配套的包（都在 GitHub）

| 包 | 管什么 | 地址 |
|---|---|---|
| `talking-video-post` | 剪停顿 / 变速 / 降噪 / 字幕 / 封面 / 体检 | 本仓库 |
| `talking-video-visual-aid` | 章节进度条 / 辅助卡片 / 缩窗 / 面板模板（填 JSON 就出） | https://github.com/Suchengxin1/talking-video-visual-aid |
| `talking-video-data-anim` | 会动的数据 / 结构动画（剪停顿波形、清单逐个点亮） | https://github.com/Suchengxin1/talking-video-data-anim |
| `article-clipper` | 公众号文章连正文图一起读进知识库 | https://github.com/Suchengxin1/article-clipper |

三个视频包 clone / 解压到同一个文件夹下（同级目录），就能串起来用。以后哪个包更新了，在它目录里 `git pull` 一次就是最新版，不用再等新 zip。

## 版本

v1.5（公开版）· 2026-12-29 `make_ass.py` 加 `--per-line` 逐行字幕（`captions_cover.py` 透传）
v1.4（公开版）· 2026-12-29 配套包地址改 GitHub 链接，加「配套的包」一览表
v1.3（公开版）· 2026-12-29 《先读我》交底段补全：画面包装包里有面板模板、第三个包负责会动动画
v1.2（公开版）· 2026-12-29 《先读我》加「装好后先跟主人交底」，写明不含画面包装
v1.1（公开版）· 2026-12-28 上 GitHub 公开：补《先读我-给你的AI.md》，授权改为公开非商业许可
v1.0 · 2026-12-26 首版（剪停顿 / 变速 / 降噪 / 字幕 / 封面 / 体检 / 结构重排）

更多说明见 `LICENSE.md` 与 `CHANGELOG.md`。有问题、照着做卡住了，欢迎在仓库提 Issue。
