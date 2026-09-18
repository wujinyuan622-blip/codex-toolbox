# 音频生成实现索引

## 本 Skill 负责

- 基于已批准脚本生成本地口播；
- 测量分段时长并生成字幕时间；
- 使用 WhisperX 对已批准脚本做强制逐词对齐；
- 筛选本地或外部授权音乐；
- 输出音频、字幕、timings 和 music plan；
- 执行音频阶段检查。
- 规划、串行执行、候补和恢复多音色批次。

## 专属代码

- `skills/tiktok-audio-builder/code/audio.py`：TTS 调用、音频准备、音乐候选、音乐选择、timings、SRT 和 audio report。
- `skills/tiktok-audio-builder/code/multi_voice.py`：确定性计划、独立子 Job、串行候补、恢复、技术矩阵、Gate 4 哈希绑定和 Legacy handoff。
- `skills/tiktok-audio-builder/code/voice_catalog.py`：校验音色资产、语言、状态和 SHA，不猜测主观音色标签。
- `skills/tiktok-audio-builder/code/README.md`：专属代码目录规则和兼容入口说明。

## 共用依赖

- `tiktok_remix/framework.py`：任务目录校验。
- `tiktok_remix/__main__.py`：统一 CLI 入口。
- `schemas/timings.schema.json`：字幕和分段时间格式约束。
- `schemas/word-timings.schema.json`：正式逐词时间、置信度和来源哈希约束。
- `schemas/music-plan.schema.json`：音乐计划格式约束。
- FFmpeg / FFprobe：拼接、测量、响度和媒体检查。

## 输入文件

- `scripts/script.json`
- `templates/audio.json`
- 可选本地音乐库 `<music-library>/music.json`
- `audio/music_selection.json`

## 输出文件

- `audio/prepared/`
- `audio/music_candidates.json`
- `audio/music_selection.json`
- `audio/segments/<segment_id>.wav`
- `audio/voice.wav`
- `audio/timings.json`
- `audio/word_timings.json`
- `audio/captions.srt`
- `audio/music_plan.json`
- `audio/audio_report.md`

## CLI 命令

```bash
python3 -m tiktok_remix validate <job-dir>
python3 -m tiktok_remix scripts check <job-dir>
python3 -m tiktok_remix audio prepare <job-dir> --music-library <music-library>
python3 -m tiktok_remix audio build <job-dir>
python3 -m tiktok_remix audio check <job-dir>
python3 -m tiktok_remix audio voices plan <batch-job>
python3 -m tiktok_remix audio voices run <batch-job> --music-library <music-library>
python3 -m tiktok_remix audio voices check <batch-job>
python3 -m tiktok_remix audio voices handoff <batch-job>
```

## Skill 3 v2 多音色

- `target_count` 缺省为 5，可由显式正整数覆盖；不足目标数量不得进入 Gate 4。
- 固定 seed 保证顺序可复现；人工可 lock、exclude 或 replace/prefer，但不能跳过资产和技术检查。
- 当前多音色 `adaptive_total` 正式支持 Gate 3 已批准且与脚本一致的 30–50 秒精确总时长：内部使用整数微秒，输入可用小数秒；速度范围为 `0.85..1.20`、最多三次 TTS，profile 为 `crisp` / `balanced` / `warm`。每个音色独立适配 speed、停顿和节奏，不改写文案、词序、批准镜头边界或总时长。
- Legacy 仅在现有 Gate 4 绑定当前 voice SHA 后生成 `audio/audio_handoff.json`。项目 V2 继续以 Stage 5 `audio_plan.json`、`timings.json`、`asset_manifest.json` 为唯一事实源。
- `voices run` 完成后生成待听审的 `audio/technical_matrix.json` 和 `reviews/gate_04/index.html`；`voices check` 保持只读；`voices handoff` 只消费当前人工批准的 `decision.json`，不会自动批准。
- 候补耗尽仍不足 `target_count` 时，不生成 Gate 4 材料；密度失败保留结构化证据，并按失败结果建议 `reopen_gate_02` 或 `reopen_gate_03`，不自动修改脚本或镜头。
- 不新增 Gate，不包含 BGM 随机化、字幕视觉包装、Skill 4 创意剪辑或自动发布。

## Legacy 逐词字幕约束

- `timings.json` 只记录句段边界；`word_timings.json` 是“读到哪个词就高亮哪个词”的唯一正式逐词时间源。
- `templates/audio.json.alignment` 必须显式配置 WhisperX wrapper 命令、语言和最低逐词置信度；项目不自动安装 WhisperX。
- 缺少配置、命令失败、输出畸形、词数或顺序不一致、低置信度、时间重叠、越过句段边界及音频/脚本哈希不一致都会阻断正式发布，不允许比例估算或其他时间回退。
- `voice.wav`、`segments/`、`timings.json`、`word_timings.json`、`captions.srt`、`music_plan.json`、`audio_report.md` 作为同一原子组发布；失败时保留上一组正式文件。
- 情绪、强调、句尾语调和整体节奏仍必须在 Gate 4 人工听审，自动检查不能替代听审结论。

## Legacy 自适应总时长

- Legacy 默认 `fixed`，严格审计已批准分段槽位。
- 可选 `adaptive_total` 只审计实际四个 profile 句间停顿、`0..500000 us` 尾部、8% 停顿预算和总时长；build 必须原样发布 prepared timings，不能重新计算边界。
- 三个有限 profile 为 `crisp=120/120/120/120+120 ms`、`balanced=240/240/240/240+240 ms`、`warm=300/450/300/450+300 ms`。
- 策略、profile 和目标时长进入缓存指纹；每条音色独立 WhisperX。V2 通过既有 Stage 5 适配，不改写 Skill 4 创意。

## 测试文件

- `tests/test_audio.py`

## 测试归属

Focused tests：

- `tests/test_audio.py`：TTS 命令、准备缓存、音乐候选和筛选、timings、SRT、music plan、audio check、CLI 和迁移契约。

Supporting regression tests：

- `tests/test_scripts.py`：验证上游脚本契约仍满足音频输入。
- `tests/test_materials.py`：验证共享媒体工具兼容入口仍可用。
- `tests/test_remixer.py`：验证混剪阶段继续消费 `voice.wav`、`timings.json`、`captions.srt` 和 `music_plan.json`。
- `tests/test_workflow.py`：验证 V2 workflow 继续消费音频阶段输出。
- `tests/test_closed_loop.py`：验证闭环任务中音频交接不会断链。

Project-level checks：

- `python3 -m unittest discover -s tests -p 'test_*.py'`

## 不负责的边界

- 不选择视频片段；
- 不混合最终视频；
- 不设计最终字幕样式；
- 不编造音乐授权、作者、BPM、来源 URL 或听审结论。

## 兼容规则

当前运行事实源已迁移到 `skills/tiktok-audio-builder/code/audio.py`。

旧入口 `tiktok_remix/audio.py` 保留为兼容层，只负责加载并转发 Skill 目录下的运行实现；`python3 -m tiktok_remix audio ...`、旧 Python import 和既有测试路径必须保持不变。
