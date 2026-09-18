---
name: tiktok-smart-remixer
description: Use when an approved product video job needs deterministic multi-version edits, packaging previews, or Mac CapCut handoff verification.
---

# TikTok 智能混剪

## 核心规则

`artifacts/06_edit/edit_decisions.json` 是唯一剪辑事实源。变体 `timeline.json` 文件是派生视图；预览、HyperFrames 项目和编辑器草稿都是证据或交付物，永远不能替代这个事实源。

Gate 5 和 Gate 6 仍必须人工批准。自动契约、媒体和时间线 QA 不能批准内容，也不能批准未签名的 GUI 观察。

## 必需流程

1. 找到 V2 Job，并运行 `python3 -m tiktok_remix validate <job-dir>`。
2. 阅读 `references/input-output.md`，并验证当前来源哈希。
3. 必须具备已批准 Scene Plan、Audio Plan、单词时间、字幕、口播、明确的授权音乐或纯口播决定、包装预设、视觉风格，以及 5 到 100 的数量。
4. 运行 Stage 6 Edit。写入前先规划完整批量；排除不合格和产品不匹配候选；保持确定性选择、片段顺序唯一、相似度最多 `0.80`，并平衡使用量。
5. 运行 Stage 7 Compose。保留全部 Anchor Cut 和口播优先混合预览；每个变体都生成独立 `caption_motion` 预览，只为 `selected_variant_id` 另外生成完整 `caption_motion` + `dynamic_packaging` + `transition_motion` HyperFrames 包装、独立 SFX stem 和带音效预览。
6. 在唯一可见的 Gate 5 停止。审核页展示全部粗剪候选，并对选中版本同时展示转场关键帧、无音效基线、音效包装版和逐事件试听；技术 QC 不是内容接受。
7. 默认 Stage 8 使用 `rendered_minimal` 交付已验证包装成片。需要原生可编辑工程时，才启用可选 Mac CapCut 路径并验证独立轨道、保存、关闭、重开和回读。
8. 在 Gate 6 停止。审核页必须明确显示音乐状态和是否完成 CapCut 原生回读；人工批准前不算最终接受，永不自动发布。

生产执行使用正式协调器：

```bash
python3 -m tiktok_remix workflow status <job-dir>
python3 -m tiktok_remix workflow resume <job-dir>
```

批准是人工针对当前哈希页面和 checkpoint 做出的动作：

```bash
python3 -m tiktok_remix workflow approve <job-dir> \
  --gate <gate_05|gate_06> --decision approved --comment "reviewed"
```

## 剪辑和包装契约

- `edit_decisions.json` 绑定已批准上游产物、当前来源哈希、选择理由和所有变体决策。
- `renders/variants/<variant_id>/timeline.json` 从决策派生，必须保留决策 ID、选择签名和来源指纹。
- `artifacts/07_compose/packaging.json` 是包装方案。HyperFrames 预览证据必须绑定自身哈希、派生时间线、timings、assets、视觉风格、基础预览和固定运行时身份。
- `caption_motion`、`dynamic_packaging` 和 `transition_motion` 相互独立。三者在 Compose 方案、决策与证据中分别绑定；不能把任一层当成主视频事实源。
- 字幕正式生成必须消费通过 Schema、音频/脚本哈希和文本顺序校验的精确逐词时间；缺失时失败，不用比例估算冒充正式字幕。
- Gate 5 展示全部变体的“粗剪 vs 字幕版”、样板参数、同步与安全状态；选中变体再额外展示完整包装版。无人物/商品占用区证据时必须标记人工复核。

## 音效包装

Stage 7 只从封闭的 `sfx-presets/catalog.json` 选择用户已授权资产。事件来自 Scene Plan、创意意图、动态包装和转场 cue；固定 seed、人声优先、最小间距、单镜头/全片上限和资产复用上限使规划可重现。没有匹配的 `whoosh` 保留 `unmatched`，不用相似但语义错误的声音填充。

Compose 以持久化决策的微秒落点渲染 48 kHz SFX stem，再与口播优先混音合成 `sfx-preview.mp4`。目录、决策、timeline、voice、music、基线、stem 和预览哈希必须一致；峰值超界、证据缺失或篡改都失败关闭。Gate 5 必须人工确认同步、口播可懂度、音量、情绪和合规语义；响度数字不能替代完整播放。

## 商品强调与 CTA

Stage 7 只消费已批准的 Scene Plan、`creative_intent.json`、脚本/事实台账、精确 timings、`dynamic_packaging_observations.json` 和封闭预设目录。代表帧观察必须为每个目标绑定 Job 内证据帧 SHA-256、归一化 bbox、递增关键帧、人物/商品/字幕/TikTok UI 占用区、置信度，以及可选静态透明 mask 与 SHA-256；Schema 校验和当前文件哈希不通过时，不规划高级效果。

封闭效果只有五类：`product.tracked_marker`、`product.outline`、`product.surface_sweep`、`product.local_magnifier` 和 `cta.generic_prompt`。固定 seed 使选择可复现；同一镜头最多一个商品主效果。商品效果缺目标、bbox、mask、安全位或固定运行时能力时，保留真实 `degraded` / `cancelled`，不得手工改成通过。通用 CTA 只允许目录内四条文案；价格、折扣、库存或功效型 CTA 必须精确绑定已批准事实台账，否则回退通用 CTA。源画面已有字幕、箭头或购买入口碰撞时取消新增 CTA。

HyperFrames 必须使用 Job 锁定的绝对二进制，保存 lint、validate/check、inspect 和 render 的 argv、stdout、stderr、退出码、版本和 SHA-256。工程通过仍不等于视觉通过：每个效果至少抽取进入、峰值、退出三帧，Gate 5 审核目标贴合、遮挡、人脸、字幕和 TikTok UI 安全。运行时 lint/inspect 失败、mask 遮挡或冻结风险都是 load-bearing failure；可交付无效果对照用于审核，但不能称为效果成功。

运行时安全约束同样是预设契约：追踪框几何只能由 GSAP `x` / `y` / `scaleX` / `scaleY` 驱动，不在 CSS 或 tween 中混用 `left` / `top` / `width` / `height`；嵌套 timed media 必须有稳定 `id`；只对已知裁切子元素声明 `data-layout-allow-overflow`；outline 的黑白 mask 只能作为 CSS luminance mask，不作为可见图层。正式 Compose H.264 代理必须按 timeline fps 生成一秒 GOP，避免预览随机 seek 长时间停帧。

若 source master 与生产规格不同，证据必须分别记录 source master 和 canonical calibration base。所有效果输出逐项保持当前校准约定的 canonical base 画布、时长容差、帧率、音轨和主轨内容；不能把缩放后的 canonical 转码说成保留 source master 画布。若任务明确要求闭合 source-master canvas，canonical 转码不得改变源画布。Gate 5 始终保持 `awaiting_content_review`，直到用户针对当前页面和哈希人工批准。

## 开场动画与镜头转场

Stage 7 为每个变体读取 `artifacts/07_compose/transition_observations.json`，分析开场和时间线中的每一个正式切点。观察必须逐项绑定事件身份、相邻镜头、代表帧及 SHA-256、语义/运动/景别/亮度关系、是否已有烧录转场、安全占用区和真实可用句柄。每个开场或切点恰好产生一条持久决策；`cut.hard` 是合法结果，不为了“有特效”强行替换硬切。

转场目录是 11 个封闭预设：`opening.focus_reveal`、`cut.hard`、`cut.directional_whip`、`cut.flash_white`、`cut.dip_black`、`cut.soft_dissolve`、`cut.radial_burst`、`cut.spin`、`cut.brush_wipe`、`cut.diagonal_wipe`、`cut.radial_zoom`。planner 使用 Edit Decisions 的固定 seed，只允许在分差不超过 5 的合格候选中做可复现选择，并限制重复和效果 family 数。已有烧录转场、关键事件、占用冲突、越界、区间重叠或句柄不足时，必须沿预设固定 fallback 链降级或保留硬切；没有真实尾句柄时不得伪造 dual-shot blend。

完整三层 HyperFrames 包装只渲染 `selected_variant_id`。固定运行时证据必须覆盖 lint、check、inspect 和 render；每个非硬切事件另抽 start / peak / end 三帧并绑定哈希。转场 `sfx_cue` 作为候选事件输入独立 SFX planner；只有匹配封闭目录并通过间距、数量、复用和人声优先约束的决策才会生成、授权和混音。Gate 5 保持 `awaiting_content_review`；Stage 8 的 CapCut／剪映原生转场映射只有在明确要求并完成独立轨道、保存重开与回读验证后才能声明，Stage 7 成片不能替代原生可编辑证据。

## CapCut 目标契约

友好版默认不要求原生编辑器；`rendered_minimal` 直接交付成片。只有任务明确要求可编辑 CapCut 工程时，Mac CapCut 才成为必需目标。剪映仍是可选 Windows 兼容/调试目标。

固定核心是 6 条逻辑轨道，映射到 7 条原生物理轨道：

| 逻辑轨道 | 原生物理轨道 |
|---|---|
| `main_video` | main video |
| `caption_motion` | caption text |
| `dynamic_packaging` | packaging visual + packaging text |
| `voiceover` | voice |
| `bgm` | music |
| `sfx` | SFX |

真实批量需要时，可以加入可选去重、sticker 或其他扩展轨道；它们不是空核心占位。Gate 5 当前批准的选中变体使用独立原生 SFX 片段；路径、落点、时长、增益和资产哈希与包装决策一致，不与静音占位同时出现。无真实事件的变体继续使用 `placeholder_silence`，音量 `0.0`，仅保持轨道可编辑。它不是音效或创意接受证明。

## GUI 证据和恢复

- Python/Host driver 报告是 `host_reported_unverified`，即使元数据写着 Computer Use 也是如此。它不能设置 `verified_native`，也不能批准 Gate 6。
- 普通 CLI 执行没有 GUI Host。它必须以 blocked 停止，不能模拟点击或接受预先创建的 JSON。
- `rendered_minimal` 的 Gate 6 需要选中成片、音乐状态和交付清单哈希；它不得声称完成 CapCut 原生验证。
- 原生 CapCut 模式的 Gate 6 仍需要 5 个当前草稿、结构化回读、独立字幕和包装开关快照、保存/关闭/重开证据、有效 PNG 截图和匹配哈希。
- 锁屏、版本漂移、焦点错误、未知弹窗或编辑器并发使用，都会在下一次点击前停止。
- 一个 `fcntl` 锁覆盖编译、GUI 验证、发布和 finalize。草稿在 Job staging transaction 中编译。任一失败时，只把注册到该 transaction 的路径移动到 `recovery/failed-drafts/`，并保留原路径、恢复路径、目录树哈希和原始错误。

## 安全门槛

- 所有上游产物和源媒体都只读处理。
- 正式输出只写入 `references/input-output.md` 记录的 V2 Job 路径。
- 不要用冻结帧、镜像、微小变速或随机滤镜伪造差异。
- 不要把压平后的包装预览用作 CapCut 主轨道。
- 不要根据 probes、哈希或抽样帧声称完整媒体已接受。
- 不自动批准 Gate 5/6，不自动导出最终媒体，也不发布。

## 完成报告

返回 Job、阶段/状态、版本数量、Gate、来源完整性结果、当前证据路径、失败/阻塞版本、原始阻塞原因和精确安全恢复命令。区分自动 QA、有限视觉抽样和人工内容接受。
