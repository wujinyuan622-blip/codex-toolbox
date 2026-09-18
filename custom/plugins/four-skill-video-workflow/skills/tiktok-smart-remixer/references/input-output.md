# 智能混剪 V2 执行契约

## 输入

所有输入都只读、已批准且绑定哈希：

- `inputs/manifest.json`, `inputs/references.json`, `inputs/brief.json`
- `product.md`
- Stages 1–5 的已批准产物
- Scene Plan、Audio Plan、口播、单词时间、字幕和授权音乐
- `templates/packaging.json`, `templates/visual-style.json`, `templates/capcut.json`
- 请求变体数量，整数 `5..100`
- `artifacts/07_compose/dynamic_packaging_observations.json`：代表帧目标观察，绑定证据帧、bbox、占用区与可选 mask SHA-256
- `skills/tiktok-smart-remixer/assets/dynamic-packaging-presets/catalog.json`：固定五类效果目录
- `artifacts/07_compose/transition_observations.json`：开场和每个正式切点的镜头关系、代表帧哈希、安全占用、烧录状态与真实句柄
- `skills/tiktok-smart-remixer/assets/transition-presets/catalog.json`：固定 11 项开场/硬切/镜头转场目录

相对媒体路径在 Job 内解析。只有 Audio Plan 声明了精确路径和 SHA-256 时，才允许绝对音乐路径。没有搜索或兜底。每个来源仍必须匹配当前正式 Source Manifest 的大小和 SHA-256。

## 正式输出

```text
artifacts/
├── 06_edit/edit_decisions.json
├── 06_edit/batch_manifest.json
├── 07_compose/packaging.json
├── 07_compose/transition_observations.json
├── 07_compose/render_report.json
└── 08_capcut/
    ├── handoff.json
    ├── assets/sfx_placeholder.wav
    ├── specs/
    ├── checks/
    └── staging/<transaction_id>/
renders/variants/version_NNN/
├── timeline.json
├── anchor-cut.mp4
├── preview.mp4
└── hyperframes/
    ├── index.html
    ├── preview.mp4
    └── verification.json
reviews/gate_05/
reviews/gate_06/
state/checkpoints/
state/approvals/
state/errors/
recovery/failed-drafts/<transaction_id>/
```

旧 `render/<run_id>/timeline.packaged.json` 树是旧版只读兼容输入。它不是 V2 生产输出，也不是剪辑事实源。

## Stage 6：Edit

`artifacts/06_edit/edit_decisions.json` 是唯一剪辑事实源。它绑定：

- 已批准上游产物版本和哈希；
- 当前正式来源哈希；
- 模式、种子、锁和请求数量；
- 每个场景的候选、源区间、目的、风险和理由；
- 每个变体的选择签名和相似度。

每个 `timeline.json` 都是派生且经过 schema 验证的投影。缓存复用会重新验证当前 Materials 资格、产品身份、源范围、Scene Plan 目的/时长、源指纹、批量唯一性、相似度和平衡的确定性选择。即使所有派生哈希能被一致重写，只要语义决策不再匹配当前输入，也必须失败。

Stage 6 停在 Gate 5A。含义、连续性、产品身份、脱发声明边界、节奏和音频同步都需要人工审核。

## Stage 7：Compose 和包装

每个变体生成：

- `anchor-cut.mp4`：仅视频的视觉剪辑；
- `preview.mp4`：口播优先的 FFmpeg 混合预览；
- `hyperframes/caption-preview.mp4`：每个变体的独立字幕动态预览；
- `hyperframes/preview.mp4`：仅 `selected_variant_id` 生成的字幕+动态包装+开场/转场预览；
- `sfx-stem.wav`：仅选中变体且存在 selected 事件时生成的 48 kHz 独立音效 stem；
- `sfx-preview.mp4`：无音效基线混入 SFX stem 后的 Gate 5 A/B 预览；
- `hyperframes/verification.json`：固定运行时证据。

混合使用口播响度归一化和 `amix normalize=0`；音乐不得降低口播增益。媒体 QA 检查解码、1080×1920 画布、时长、是否有音频，以及实测 LUFS/true peak。这些检查不批准内容。

`packaging.json` 保持 `caption_motion`、`dynamic_packaging` 和 `transition_motion` 独立。三层都必须是 `portable_verified`。所有字幕预览必须绑定通过 Schema、音频/脚本哈希和段落文本顺序校验的精确逐词时间；缺失则正式 Compose 失败。HyperFrames 证据绑定方案、时间线、timings、word timings、catalog、assignment、assets、视觉风格、基础预览、固定二进制身份和精确 lint/check/inspect/render 命令。拒绝 Job 提供的任意 HTML、CSS 或 JavaScript。

`dynamic_packaging.mode=structured_v1` 绑定观察文件、目录、固定 seed 和整批 decisions。观察目标使用归一化 bbox 和递增关键帧；outline / surface sweep 的静态 mask 必须位于 Job 内并匹配 SHA-256。四类商品效果与一类通用 CTA 是封闭白名单，同一镜头最多一个商品主效果。事实型 CTA 需精确绑定 script 与 fact ledger；否则只用四条批准通用文案。缺能力、证据或安全位时保留 `degraded` / `cancelled`，不能删除失败记录或改写为成功。

`transition_motion.mode=structured_v1` 为开场和时间线中每个正式切点恰好保存一条决策。封闭目录包含 `opening.focus_reveal`、`cut.hard`、`cut.directional_whip`、`cut.flash_white`、`cut.dip_black`、`cut.soft_dissolve`、`cut.radial_burst`、`cut.spin`、`cut.brush_wipe`、`cut.diagonal_wipe`、`cut.radial_zoom`。固定 seed 只在分差不超过 5 的合格候选中选择；硬切是合法输出。烧录转场、关键占用、区间重叠、越界或句柄不足按固定 fallback 降级/取消。dual-shot 必须使用真实相邻源素材和尾句柄，不能从已拼接粗剪中伪造。

`sfx_packaging.mode=structured_v1` 绑定封闭目录、固定 seed、数量/间距/复用约束和全部事件决策。人声反应不得覆盖口播；不匹配 cue 保留 `unmatched`。渲染证据绑定目录、决策、timeline、voice、music、基线、stem 和 SFX 预览 SHA-256，旧文件在无事件时会原子移除。Gate 5 同时展示无音效基线、音效版、原声音效和成片时间点；任一哈希或任务内原声文件不一致时只能 `manual_review_required`。

固定 HyperFrames 证据必须记录绝对二进制、版本、SHA-256，以及 lint、validate/check、inspect、render 的完整命令和输出。工程通过后仍需每效果进入/峰值/退出三帧 contact sheet；mask 遮挡、媒体冻结、目标漂移、字幕/人脸/TikTok UI 碰撞均会阻止内容通过。

`verification.json` 的 `portable_verified` 只表示上述四阶段工程通过。内容审核还必须确认：tracked marker 的 GSAP transform bbox 没有漂移；magnifier 的稳定 media id 没有冻结；surface sweep 的 `data-layout-allow-overflow` 只出现在裁切扫光子元素；outline 的灰度图仅作为 luminance mask。正式 Compose H.264 输出还应在命令证据中记录从 fps 派生的一秒 GOP 参数。

Gate 5B 审核全部变体的粗剪与字幕版，并对选中变体增加完整三层包装对比。每个非硬切转场必须提供 start / peak / end 帧及完整动态播放；人工审核字幕样板/参数、逐词同步、安全区和遮挡，以及产品图、转场、效果、口播响度、BGM/SFX、关键帧和 CTA。转场 `sfx_cue` 进入独立 SFX planner；只有 selected 决策会生成、授权并混入 SFX 预览。缺少人物/商品占用区证据时状态是 `manual_review_required`。`portable_verified` 不是 CapCut 原生证据，也不是人工内容批准。本轮未执行 CapCut/剪映回读时，不得宣称原生可编辑通过。

真实媒体校准若先把 source master 规范化为不同画布的 canonical base，manifest 和报告必须明确区分两者；效果输出只可声明保持 canonical base 的画布、时长容差、帧率、音轨和主轨绑定，不能声称保持 source master 画布。若验收明确要求 source-master canvas，允许为随机 seek 稳定性做同画布 H.264 稠密 GOP 转码，但不得缩放；manifest 必须绑定源 SHA-256、转换命令和 canonical SHA-256。取消效果的 baseline 只是比较证据，不是效果成功。Gate 5 页面保持 `awaiting_content_review`，直到用户人工批准当前哈希证据。

## Stage 8：Mac CapCut

生产声明 `required_targets: ["capcut"]`。剪映是可选 Windows 兼容/调试路径。缺少它永远不能阻塞 Mac 完成。

6 条逻辑轨道映射到 7 条原生物理轨道：

```text
main_video          -> main_video
caption_motion      -> caption_motion
dynamic_packaging   -> dynamic_packaging_visual + dynamic_packaging_text
voiceover           -> voiceover
bgm                 -> bgm
sfx                 -> sfx
```

字幕和动态包装元素必须非空、互不重叠，并可独立开关。主轨道使用源剪辑，不使用压平后的包装视频。去重/sticker 轨道是可选扩展。

`transition_motion` 是 Stage 7 的独立 Compose 决策与渲染层。`rendered_minimal` 可以交付三层已验证成片，但这不证明 CapCut／剪映中的原生转场可编辑。只有任务明确要求，并完成转场轨道/原生能力映射、保存、关闭、重开和结构化回读后，才能把它加入 Stage 8 原生交接声明；否则保持 `not_verified_native`。

`sfx_placeholder.wav` 的 kind 是 `placeholder_silence`，音量 `0.0`，时长等于时间线时长。它保留一条可编辑 SFX 轨道；它不是音效、授权声明或创意接受结果。

已通过当前 Gate 5 的选中变体将每个 selected 决策映射成独立原生 SFX 片段，路径、起点、时长、线性音量和哈希来自持久化决策。无真实事件的变体使用 `sfx_placeholder.wav`：其 kind 为 `placeholder_silence`、音量 `0.0`、时长等于时间线时长。真实事件和静音占位不在同一变体 SFX 轨道中共存。

### GUI 信任边界

普通 CLI 没有 Computer Use Host，会保持 blocked。它不得接受伪造 dict、假草稿、仅 JSON 证据或无效截图。Host 观察是 `host_reported_unverified`；Host/tool/run/session 元数据是自报告，不是签名，不能自动批准 Gate 6。

Gate 6 `draft_review` 需要 5 个当前变体，并具备：

1. 当前 CapCut 9.1.0 运行时和模板身份；
2. 七条结构化物理轨道和完整逻辑绑定；
3. 字幕关闭/恢复且无连带变化；
4. 包装关闭/恢复且无连带变化；
5. 保存、关闭、重开，并得到相同结构化回读；
6. 有效当前 PNG 截图和匹配证据哈希；
7. 无离线媒体、未知弹窗、焦点漂移或锁屏。

只有这样页面才能显示 `awaiting_approval`。`blocked` 或 `preparing` 页面没有 GUI 证据，不能批准。`draft_review` 不是最终导出批准。`final_review` 只有在明确人工授权后才开始，且永不意味着发布。

### Transaction 恢复

一个 `fcntl.flock` 覆盖编译、GUI 验证、发布和 finalize。5 个草稿在 `artifacts/08_capcut/staging/<transaction_id>/` 下编译。外部编译器运行前，必须注册每个计划路径。失败时，只移动该 transaction 的 staged/published 路径到 `recovery/failed-drafts/<transaction_id>/`；manifest 记录原路径、恢复路径、目录树 SHA-256 和原始错误。绝不移动已有草稿来解决冲突。

## 状态和恢复

```bash
python3 -m tiktok_remix workflow status <job-dir>
python3 -m tiktok_remix workflow resume <job-dir>
```

恢复会在验证当前指纹、schema、输出哈希和证据后，从最早过期或失败阶段开始。只有包装变化时保留 Edit Decisions。输入、决策或来源变更会使依赖前缀失效。失败会保留原始命令/错误证据。

## 交接回复

返回 Job、阶段/状态/Gate、请求/成功/阻塞数量、来源完整性、当前证据路径、`required_targets`、轨道映射、GUI 信任级别、原始阻塞原因和精确安全恢复命令。分别标注自动 QA、有限视觉抽样和人工审核。
