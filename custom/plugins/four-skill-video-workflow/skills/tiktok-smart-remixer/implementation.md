# 智能混剪实现索引

## 本 Skill 负责

- 基于素材、脚本、音频、字幕和模板生成多版本混剪计划；
- 生成时间线；
- 渲染 FFmpeg 粗剪；
- 执行基础 QC；
- 处理包装实验和编辑器交接。

## 专属代码

- `skills/tiktok-smart-remixer/code/remixer.py`：批量规划、变体选择、时间线生成、恢复状态。
- `skills/tiktok-smart-remixer/code/render.py`：FFmpeg 粗剪渲染和基础媒体 QC。
- `skills/tiktok-smart-remixer/code/packaging.py`：字幕、CTA、动效和响度包装；加载商品强调预设和代表帧观察，生成事实受控、固定 seed 的结构化决策，并保留安全降级/取消。
- `tiktok_remix/transition_motion.py`：加载 11 个封闭转场预设与逐切点观察，按固定 seed 评分、受控随机、fallback、安全取消和硬切保留生成 `transition_motion` 决策。
- `tiktok_remix/hyperframes_adapter.py`：在选中变体的正式三层项目中渲染开场、单切点 overlay 和具备真实句柄的 dual-shot 转场；未知预设或伪句柄失败关闭。
- `skills/tiktok-smart-remixer/code/sfx_packaging.py`：校验封闭音效目录，收集 cue，执行人声优先、间距、数量和复用约束，生成确定性事件决策及哈希。
- `skills/tiktok-smart-remixer/code/render.py`：按持久化事件落点渲染 48 kHz SFX stem，混入口播优先预览并检查响度和真峰值。
- `skills/tiktok-smart-remixer/code/editor_handoff.py`：CapCut / 剪映交接包、草稿编译和证据校验。
- `skills/tiktok-smart-remixer/code/jianying_ui.py`：剪映 UI 辅助逻辑和真实 UI 证据边界。
- `skills/tiktok-smart-remixer/code/README.md`：专属代码目录规则和兼容入口说明。
- `skills/tiktok-smart-remixer/assets/sticker-presets/`：包装阶段的贴纸素材、透明 Alpha 动画、场景索引和使用说明。
- `skills/tiktok-smart-remixer/assets/dynamic-packaging-presets/catalog.json`：四类商品强调和一类通用 CTA 的封闭效果目录。
- `skills/tiktok-smart-remixer/assets/transition-presets/catalog.json`：开场、硬切和九类镜头转场的 11 项封闭目录、时长、适用关系、句柄要求、fallback 与 SFX cue。
- `skills/tiktok-smart-remixer/assets/sfx-presets/catalog.json`：12 个用户确认 TikTok 商业使用范围的封闭本地音效目录；不推断许可证名称或可转授权。

## 共用依赖

- `tiktok_remix/framework.py`：任务目录校验。
- `tiktok_remix/__main__.py`：统一 CLI 入口。
- `schemas/remix-batch.schema.json`：批量混剪请求格式约束。
- `schemas/timeline.schema.json`：时间线格式约束。
- `schemas/dynamic-packaging-observations.schema.json`：代表帧、bbox、占用区和可选 mask 观察契约。
- `schemas/dynamic-packaging-preset-catalog.schema.json`：商品强调与 CTA 封闭预设契约。
- `schemas/transition-observations.schema.json`：开场/逐切点代表帧、镜头关系、安全占用和句柄契约。
- `schemas/transition-preset-catalog.schema.json`：11 个封闭转场预设、render mode、时长、适用条件和 fallback 契约。
- `materials/materials.json`：上游素材清单。
- `scripts/script.json`：上游脚本。
- `audio/voice.wav`、`audio/timings.json`、`audio/captions.srt`、`audio/music_plan.json`：上游音频交接。

## 输入文件

- `materials/materials.json`
- `scripts/script.json`
- `audio/voice.wav`
- `audio/timings.json`
- `audio/captions.srt`
- `audio/music_plan.json`
- `templates/remix.json`

## 输出文件

- `render/<run_id>/batch_manifest.json`
- `render/<run_id>/batch_report.json`
- `render/<run_id>/versions/version_NNN/timeline.json`
- `render/<run_id>/versions/version_NNN/roughcut.mp4`
- `render/<run_id>/versions/version_NNN/qc.json`
- `render/<run_id>/versions/version_NNN/status.json`
- 编辑器交接目录和证据文件。

## CLI 命令

```bash
python3 -m tiktok_remix validate <job-dir>
python3 -m tiktok_remix remix plan <job-dir>
python3 -m tiktok_remix remix run <job-dir>
python3 -m tiktok_remix remix resume <job-dir>
python3 -m tiktok_remix remix handoff <job-dir>
```

## 测试文件

- `tests/test_remixer.py`
- `tests/test_packaging_contract.py`
- `tests/test_packaging_planner.py`
- `tests/test_packaging_workflow.py`
- `tests/test_sticker_preset_library.py`
- `tests/test_sticker_matching.py`
- `tests/test_capcut_adapter.py`
- `tests/test_jianying_adapter.py`
- `tests/test_hyperframes_adapter.py`
- `tests/test_workflow.py`
- `tests/test_dynamic_packaging.py`
- `tests/test_compose.py`
- `tests/test_review.py`

## 测试归属

Focused tests：

- `tests/test_dynamic_packaging.py`：观察文件路径/哈希、固定 seed 规划、事实型/通用 CTA、降级和取消。
- `tests/test_transition_motion.py`：11 个目录契约、逐 formal anchor 覆盖、固定 seed、best-5 多样性、句柄/安全降级、fallback、硬切和 Schema/哈希绑定。
- `tests/test_compose.py`：Stage 7 绑定观察、目录、决策、SFX stem/预览、哈希证据、原子发布和篡改失败关闭。
- `tests/test_hyperframes_adapter.py`：商品/CTA 与转场 renderer、三层项目、固定运行时命令、资产哈希、真实句柄和失败关闭。
- `tests/test_review.py`：Gate 5 持久化证据、正式身份、转场关键帧、无音效/音效 A/B、逐事件试听和人工审核边界。
- `tests/test_sfx_packaging.py`：目录资产身份、cue 匹配、确定性、人声冲突和数量约束。
- `tests/test_capcut_adapter.py`：选中变体真实 SFX 独立片段与无事件静音占位兼容。

- `tests/test_remixer.py`：批量规划、时间线、run/resume 状态、渲染、QC、CapCut/剪映交接、安全边界、CLI 和迁移契约。
- `tests/test_packaging_contract.py`：包装能力契约、编辑器能力注册和兼容性校验。
- `tests/test_packaging_planner.py`：包装计划、packaged timeline 生成和迁移契约。
- `tests/test_packaging_workflow.py`：包装阶段 resume、批量执行、失败隔离和报告。
- `tests/test_sticker_preset_library.py`：贴纸索引、场景规则、分层动画目标和素材哈希。
- `tests/test_sticker_matching.py`：镜头语言匹配、弹性时长、转场锚定、位置回退和人工 Gate 状态。

Supporting regression tests：

- `tests/test_materials.py`：验证素材清单仍能作为混剪输入。
- `tests/test_scripts.py`：验证脚本片段和类别仍能作为混剪输入。
- `tests/test_audio.py`：验证音频、timings、字幕和 music plan 仍能作为混剪输入。
- `tests/test_capcut_adapter.py`：验证 CapCut 交接适配和草稿证据边界。
- `tests/test_jianying_adapter.py`：验证剪映交接适配和真实 UI 证据边界。
- `tests/test_hyperframes_adapter.py`：验证 HyperFrames 预览包装交接。
- `tests/test_workflow.py`：验证 V2 workflow 阶段流转和交接状态。

Project-level checks：

- `python3 -m unittest discover -s tests -p 'test_*.py'`

## 不负责的边界

- 不修改上游素材、脚本或音频；
- 不自动批准内容；
- 不自动发布；
- 不把 FFmpeg 粗剪、HyperFrames 预览或编辑器草稿当成唯一事实源；
- 不伪造 CapCut / 剪映 GUI 证据。
- 不在 renderer 内猜测目标追踪或自动生成不受审核的 mask；静态能力不能安全适配移动目标时降级/取消。
- 不把 HyperFrames 工程通过、有限三帧抽样或 canonical base 对照当成人工视觉接受。

## 真实媒体校准要求

校准 Job 只写入指定 `jobs/calibration/...`，源媒体只读。输入 manifest 分开记录 source master 与 canonical calibration base；后者是效果输出的媒体契约。观察先经 Schema 和实文件 SHA-256 校验，再用固定 seed 调用现有 planner；renderer 只消费 planner 持久化决策。

每个项目保留固定 HyperFrames runtime 身份与 lint、validate/check、inspect、render 原始证据。任何非零退出码保持原状，不因其他阶段通过而覆盖；无法渲染的效果可用 unchanged baseline 作为 Gate 5 对照，但状态必须是 `cancelled` 或 `failed`。每个效果检查进入、峰值、退出三帧并生成 contact sheet；自动媒体检查、有限视觉抽样和用户 Gate 5 分别报告。

SFX 校准同样只消费已批准的粗剪和当前音频产物。`packaging.json` 保留所有 selected/unmatched/suppressed 决策；`render_report.json.sfx_evidence` 绑定目录、决策、timeline、voice、music、基线、stem 和音效预览哈希。自动 QA 只证明可解码、时长和有限声学指标；完整播放与情绪/合规适配仍属 Gate 5。

商品强调 renderer 遵循 HyperFrames 运行时边界：tracked marker 初始位置及 bbox 插值全部使用 GSAP transform 几何；magnifier 内层视频使用稳定 DOM id；surface sweep 仅在受裁切的扫光子元素上声明受控 overflow；outline 将灰度 mask 用作 CSS luminance mask，以低填充和轮廓光呈现。Compose 的 H.264 anchor/preview 编码命令从 timeline fps 派生 `-g` 与 `-keyint_min`，同时设置 `-sc_threshold 0`，使一秒随机 seek 有稳定关键帧，不硬编码 30 fps。

转场真实媒体校准必须覆盖开场和每个正式切点。观察文件逐事件绑定左右帧哈希，`baked_transition`、关键占用和真实句柄决定是否可装饰；planner 以固定 seed 只在 best-5 合格池内选择，保留 `cut.hard`，且同一批最多使用三种非硬切 family。没有原始 source tail/head handle 时，dual-shot 预设保持不合格，只允许安全的 opening、single overlay 或硬切。正式三层项目仅渲染选中变体，转场 start/peak/end 和完整 preview 进入 Gate 5；`sfx_cue` 进入独立 SFX planner，只有 selected 决策代表已生成、授权和混音。

## 兼容规则

当前混剪核心运行事实源已迁移到：

- `skills/tiktok-smart-remixer/code/remixer.py`
- `skills/tiktok-smart-remixer/code/render.py`
- `skills/tiktok-smart-remixer/code/packaging.py`
- `skills/tiktok-smart-remixer/code/editor_handoff.py`
- `skills/tiktok-smart-remixer/code/jianying_ui.py`

旧入口 `tiktok_remix/remixer.py`、`tiktok_remix/render.py`、`tiktok_remix/packaging.py`、`tiktok_remix/editor_handoff.py` 和 `tiktok_remix/jianying_ui.py` 保留为兼容层，只负责加载并转发 Skill 目录下的运行实现；`python3 -m tiktok_remix remix ...`、旧 Python import 和既有测试路径必须保持不变。

包装和编辑器交接归入 Smart Remixer，但证据边界不放宽：CapCut / 剪映草稿是交接目标，不是核心状态；只有测试、doctor、真实 UI 证据或用户明确代理授权支持时，才能说对应 GUI 步骤已验证。
