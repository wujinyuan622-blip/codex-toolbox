# 项目说明与协作规则

## AGENTS.md 是什么

- `AGENTS.md` 是本项目给 Codex / Agent 读取的项目级说明文件。
- 它不是运行时代码，也不是最终产品说明书；它的作用是让后续进入本仓库的 Agent 快速知道：
  - 这个项目要解决什么问题；
  - 输入和输出是什么；
  - 核心模块如何分工；
  - 执行任务时必须遵守哪些工作习惯、验证边界和交付规则。
- 因此本文件既要记录项目内容，也要记录协作规则。项目细节以仓库内 `skills/`、`docs/`、`schemas/`、`tests/` 和 `tiktok_remix/` 的当前事实为准。

## 项目目的

- 本项目是一个“四个 Skill 驱动的 TikTok 带货视频混剪工作流”。
- 目标是把产品事实、原始素材、脚本、配音、字幕、音乐和模板，组织成可验证、可恢复、可批量生成的视频生产流程。
- 系统主要产出 5–100 条结构合理、差异明确、可审核的 TikTok 产品视频变体，并支持 FFmpeg 粗剪、HyperFrames 受限预览、Mac CapCut 交接和 Windows 剪映兼容/调试路径。
- 系统不承诺“爆款”，也不自动发布；它的价值是把素材、脚本、音频、剪辑、包装和审核证据串成稳定流程。

## 核心输入

- Product Intake 与合规边界：产品图片、`product_intake.json`、`product.md`、`inputs/brief.json`、`inputs/manifest.json`、`inputs/references.json`。Product Intake 是 Gate 0 前置事实边界，不是第五个生产 Skill；它先确认商品身份和事实，不在此阶段分析生产视频。
- 原始或标准化素材：原始产品视频、`materials/materials.json`、V2 `artifacts/01_research/materials.json`。
- 审核后的脚本和场景计划：`scripts/script.json`、`inputs/scene_plan.json`、`artifacts/04_scene_plan/scene_plan.json`；优化目标还包括正式多视频分镜和 `creative_intent.json`。
- 音频与字幕：`audio/voice.wav`、`audio/timings.json`、`audio/captions.srt`、`audio/music_plan.json`，或 V2 `artifacts/05_assets_audio/`。
- 模板与风格：`templates/remix.json`、`templates/audio.json`、`templates/packaging.json`、`templates/visual-style.json`、`templates/capcut.json`。

## 核心输出

- 整条素材分类、Job 内分类索引视图、精确镜头清单、语义检索索引、标准化素材包和人工 Gate 审核页面。
- 结构化脚本、脚本检查报告、语义节拍、主备镜头、多视频 Scene Plan、意图级创意交接和对应 Gate 证据。
- 本地口播、分段 timings、字幕、音乐计划、音频报告和 Gate 4 审核页面。
- 多版本剪辑决策、时间线、FFmpeg 粗剪、包装预览、质量检查报告和恢复状态。
- CapCut / 剪映交接包、草稿证据、GUI 信任边界记录和最终人工审核入口。

## 四个 Skill 分工

- `tiktok-material-standardizer`：负责只读扫描生产素材，先做整条素材分类和分类索引视图，再做精确镜头切分、商品身份/动作/部位/景别/风险分类，最后输出语义检索索引、替换池、缺口报告和正式素材包。
- `tiktok-script-builder`：负责基于已批准商品事实和 Skill 1 正式索引进行结构路由、事实受控口播、语义节拍、主备镜头匹配与精确复核，并输出供 Skill 4 执行的创意意图；不重新扫描或全量分类原始素材。
- `tiktok-audio-builder`：负责基于已批准脚本生成本地口播、字幕 timings、授权音乐计划和音频检查证据。
- `tiktok-smart-remixer`：负责把 Skill 2 创意意图和 Skill 3 音频资产转换为具体剪辑参数、字幕视觉包装、贴纸动画、动态特效、转场、SFX 放置/混音、多版本时间线、FFmpeg 粗剪和 CapCut / 剪映交接；不重新设计脚本语义。

## 实现位置

- 每个 Skill 的入口说明在 `skills/<skill-name>/SKILL.md`。
- 每个 Skill 的专属实现说明在 `skills/<skill-name>/implementation.md`。
- 每个 Skill 的专属运行代码放在 `skills/<skill-name>/code/`。
- 共用逻辑、统一 CLI、任务目录校验和兼容入口保留在 `tiktok_remix/`。
- 数据契约放在 `schemas/`，设计与研究记录放在 `docs/`，测试放在 `tests/`。

## 相关设计文档

- `docs/项目总览.md`：项目目的、输入输出、四个 Skill、事实源和边界。
- `docs/Agent 角色设计.md`：可借鉴 Hermes 的 Agent 角色分工，以及各角色的职责、输入、输出和边界。
- `docs/Memory 与 Soul 设计.md`：可借鉴 Hermes 的 Memory / Soul 设计，以及它们在本项目中的作用和限制。
- `docs/文档整理规则.md`：`docs/` 目录中文化、凝练和文件名整理规则。

## 和 Hermes 的区别

- 本项目是“本地文件和 Gate 驱动的视频生产工作流”：核心状态保存在 Job 目录、artifacts、reviews、renders、state 和 recovery 里。
- Hermes 更偏“多 Agent 会话 / 消息总线 / 群聊协作层”：重点是跨 Agent 对话、@mention、共享频道、跨会话协调。
- 本项目可以借鉴 Hermes 的沟通和协作思想，但当前核心不是群聊系统，也不是常驻 Agent 网络。
- 本项目的事实源是结构化文件、哈希、Schema、测试、Gate 审核和媒体证据；不能把聊天记录或面板状态当成剪辑事实源。

## 工作流

- 一次只开发和验证一个核心 Skill。
- 当前 Skill 的专属测试任务完成前，不开始、不安排其他核心 Skill。
- 每完成一个 Skill 的实现后，要运行 focused tests、有限范围真实媒体测试、源文件完整性检查，并执行 `ponytail-review`。
- 优先使用 Codex 原生能力、FFmpeg 和 Python 标准库；不要轻易新增外部服务或依赖。
- 执行过程中要在关键阶段提供简洁进度反馈。

## 进度汇报习惯

- 执行多步骤任务时，要说明“当前第几项 / 总共几项 / 还剩几项”。
- 每完成一个任务，要用简洁易懂的语言总结：
  - 做了什么；
  - 验证了什么；
  - 是否还有风险或未完成点；
  - 下一项任务是什么。
- 这里的“任务”优先指执行清单里的大步骤、票据或阶段，例如 01、02、03，而不是每一条 shell 命令。

## Markdown 书写习惯

- 项目内新增或更新的 Markdown 文件，尽量使用简体中文。
- 工作习惯、执行规则、任务清单、审核说明、Obsidian 同步内容等面向用户阅读的 Markdown，默认使用中文。
- 必要的机器字段、文件名、命令、代码标识、哈希、测试名和第三方工具名可以保留英文。
- `docs/` 目录下的 Markdown 要逐步中文化和凝练；新增文档优先使用中文文件名，已有英文文件名可在确认引用后逐步改为中文。

## 友好版 Gate 0 入口

详细复用规则：`docs/friendly-gate0.md`。

新商品任务不得直接启动 Skill 1。首条用户提示必须说明：四个 Skill 依次完成素材整理、内容设计、剪辑制作和成片检查；Gate 0 先确认素材目录、商品信息、输出语言和商业授权，批准后才进入 Skill 1，当前不分析视频内容。

然后只索要：

1. 视频素材文件夹
2. 产品图片文件夹

收到路径后：

- 只检查目录可读性、统计视频/图片数量，并集中识别产品图片。
- 不分析视频、不计算正式哈希、不切镜头、不建 Job、不启动 Skill 1。
- 图片能确认的商品与包装事实不再追问；只一次询问图片无法证明的输出语言和商业授权。
- 用户未反对时，默认 TikTok、9:16、30 秒、1 条。
- Gate 0 必须直接在对话中用 Markdown 表格审核，不生成、修改、验证或打开 HTML。
- 同一条回复提供固定 Skill 1 方案：A 标准全量甄选、B 快速精选、C 多角度素材池。
- 要求用户一次回复：`批准 Gate 0，选择 Skill 1 方案 A/B/C。`
- 批准后只记录结论并停在 Skill 1 开始前，不重写审核内容，不自动生产。
- 进度只显示当前 Gate、已完成、下一步和剩余 Gate。
