# 更新记录

## v1.5（公开版）— 2026-12-29
- `make_ass.py` 新增 `--per-line`：字幕逐行各自出现时间（第 1 行说到才出、第 2 行说到才出，同页一起收）；`captions_cover.py` 透传 `--per-line`
- 实测：Day7（第 78 条）的 `clean.srt` + 断句稿 + `--font-scale 0.85 --per-line` 出的 ASS 与当时手写 `align2.py` 的产物逐字节一致（111 行）

## v1.4（公开版）— 2026-12-29
- 《先读我》与 README 里的配套包地址改成 GitHub 仓库链接；README 加「配套的包（都在 GitHub）」一览表

## v1.3（公开版）— 2026-12-29
- 《先读我》交底段补全：画面包装包 `talking-video-visual-aid` 里有面板模板（填 JSON 就出）；第三个包 `talking-video-data-anim` 负责会动的数据/结构动画

## v1.2（公开版）— 2026-12-29
- 《先读我》加「装好后先跟主人交底」：写明本包能做什么、**不含画面包装**（章节进度条 / 辅助卡片 / 缩窗，那是配套包 `talking-video-visual-aid`），避免装完以为能出全套特效
- README「本包不含」那句补上配套包名字

## v1.1（公开版）— 2026-12-28
- 上 GitHub 公开：https://github.com/Suchengxin1/talking-video-post
- 新增《先读我-给你的AI.md》：写给「拿到工具包的人的 AI」的上手说明（体检 → 先问再动手 → 流水线 → 验收 → 交片）
- 授权改为公开非商业许可（见 `LICENSE.md`）；清理内部交付流程字样

## v1.0 — 2026-12-26
- 首个整理版：剪停顿、变速、降噪、响度归一、字幕、封面、发布前体检、结构重排
- 收尾三件套：`doctor.py`（环境体检 + 文档自检）、`verdict.py`（统一验收 → verdict.json，量不到不算过）、
  `review.py`（本地审片页：安全区遮罩 + 字幕逐句写意见）
- 去除个人路径，安装脚本改为包内 vendor 目录自建
