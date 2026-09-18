# 音频模块契约

## 输入

- `scripts/script.json`
- V2：已批准的 `artifacts/03_script/script.json`
- V2：已批准的 `artifacts/04_scene_plan/scene_plan.json`
- `templates/audio.json`
- 可选本地 `<music-library>/music.json`

`templates/audio.json` 示例：

```json
{
  "tts": {
    "command": ["/path/to/python", "-m", "mlx_audio.tts.generate"],
    "model": "mlx-community/Kokoro-82M-4bit",
    "voice": "af_heart",
    "language": "a",
    "speed": 1.0
  },
  "delivery_reference": "explainer_165",
  "speed_min": 0.85,
  "speed_max": 1.20,
  "pause_ms": 120,
  "alignment": {
    "command": ["/path/to/python", "/path/to/whisperx_align.py"],
    "language": "en",
    "min_word_confidence": 0.5
  },
  "variant_count": 5,
  "music_required": false,
  "external_search": true,
  "allowed_licenses": ["CC0", "CC-BY"]
}
```

配置的 Python 必须为 3.10 或更新版本，并安装开源 `mlx-audio` 包。项目包本身保持无依赖。

### Legacy 交付策略

Legacy Job 的 `delivery` 是可选对象；未配置 `delivery.slot_policy` 时默认 `fixed`，继续使用脚本已批准的分段槽位。只有 Legacy Job 可以配置自适应总时长：

```json
{
  "delivery": {
    "slot_policy": "adaptive_total",
    "target_duration_us": 30000000,
    "pause_profile": "balanced"
  }
}
```

`adaptive_total` 只固定总时长和分段顺序；`target_duration_us` 必须是 Gate 3 已批准、与脚本一致的 30–50 秒精确总时长。配置内部使用整数微秒，输入可用小数秒表达；上例的 `30000000` 仍是合法的 30 秒值。只有 `fixed` 可按已批准模板扩大速度范围；`adaptive_total` 始终使用 `0.85–1.20`。它采用以下精确停顿：

- `crisp`：句间 `120000/120000/120000/120000 us`，目标尾部 `120000 us`。
- `balanced`：句间 `240000/240000/240000/240000 us`，目标尾部 `240000 us`。
- `warm`：句间 `300000/450000/300000/450000 us`，目标尾部 `300000 us`。

四个句间停顿必须严格匹配 profile；尾部必须在 `0..500000 us`，总停顿不得超过总时长的 8%。`fixed` 与 `adaptive_total`、不同 profile 和不同目标时长的准备缓存相互隔离，不能复用。每个音色都必须对自己的最终 `voice.wav` 独立运行 WhisperX，不能共用逐词时间轴。`audio check` 会复算 prepared narration fingerprint，并将每个正式 segment 的 SHA-256 与 prepared state 对照。

### Legacy 多音色批次

- 输入：`audio/multi_voice_plan.json`、已批准脚本、音频模板、客观 voice catalog 和固定音乐清单。
- 计划：`target_count` 缺省为 `5`，可由显式正整数覆盖（`1` 为单音色）；支持 lock、exclude、preferred/replacement 和固定 seed。
- 中间事实：`audio/candidate_voices.json`、`audio/batch_state.json`、`audio/voices/<slot>/<attempt>/`和 `audio/technical_matrix.json`。
- 审核：仍是 `reviews/gate_04/`；决策绑定 plan SHA、matrix SHA 和每条正式 voice SHA。
- 交接：Legacy 生成 `audio/audio_handoff.json`，只列出当前人工批准音色。V2 继续使用 Stage 5 三件套，不另造 handoff。

每个音色独立适配 speed、停顿和节奏，并独立运行 WhisperX；文案、词序、批准镜头边界和总时长不得变化。候补耗尽仍不足 `target_count` 时，不得生成 Gate 4 材料或进入 Gate 4；密度失败必须保留结构化证据，并按失败结果建议 `reopen_gate_02` 或 `reopen_gate_03`，不得自动改写脚本或镜头。

## 准备阶段交接

先运行 `audio prepare`。它会在 `audio/prepared/` 下写入可复用口播，并生成已验证的 `audio/music_candidates.json`。候选文件包含绝对媒体路径、实测时长、授权元数据和 SHA-256。Codex 只能给其中 `tracks` 数组里的条目排序。

口播缓存指纹覆盖已批准脚本的当前原始文件 SHA-256、TTS 命令、模型、声音、语言、速度、节奏参考和速度边界。即使脚本内容未变、只重新格式化 JSON，原始文件哈希变化也会重新生成准备好的口播。

Legacy 正式口播必须配置 `delivery_reference`、`speed_min` 和 `speed_max`；速度边界必须为正数且 `speed_min <= speed_max`。只有 `fixed` 可以在批准模板中扩大示例的 `0.85–1.20` 范围；`adaptive_total` 的硬范围始终是 `0.85–1.20`，并只交付 Gate 3 已批准且与脚本一致的 30–50 秒精确总时长。`fixed` 时脚本总时长与每个已批准分段时长按整数微秒取整后必须严格相等，任何非零差异都在准备入口阻断。

正式字幕还必须配置 `alignment`。其中 `command`、`language` 和 `min_word_confidence` 都是必需项，最低逐词置信度必须为数值且位于 `0.50–1.00`；`0.50` 是允许的边界值。wrapper 只对已批准 Script 分段文本执行 WhisperX 强制对齐，不执行自由转写；命令、语言、最低置信度和 wrapper SHA-256 都进入缓存指纹。准备缓存的哈希集合同时覆盖最终响度标准化后的 `voice.wav` 和 `word_timings.json`。

## Agent 选择

在 `audio prepare` 之后、`audio build` 之前写入 `audio/music_selection.json`：

```json
{
  "brief": {
    "moods": ["energetic", "confident"],
    "energy": 4,
    "bpm_range": [105, 125],
    "instrumental_required": true,
    "minimum_track_duration": 8,
    "avoid": ["sad"]
  },
  "rankings": [
    {
      "music_id": "music_003",
      "score": 87,
      "reason": "The clean fast pulse supports the Hook and product demo."
    }
  ]
}
```

## 输出

### V2 Job

- 候选：`inputs/audio_plan.json`
- `artifacts/05_assets_audio/audio_plan.json`
- `artifacts/05_assets_audio/timings.json`
- `artifacts/05_assets_audio/asset_manifest.json`
- `artifacts/05_assets_audio/assets/`
- `reviews/gate_04/05_assets_audio.validation.json`
- `reviews/gate_04/index.html`

Audio Plan `version=1.1` 必须用 `approved_voice` 声明同一 `jobs/` 根下的 Legacy 批次、`slot_id` 和 `voice_id`。Stage 5 会通过现有 `audio_handoff.json` 校验当前 Gate 4 decision、technical matrix 和正式资产，并要求候选 voice、显式 timings、word timings 与该批准音色的 SHA 完全一致；任何批准或媒体漂移都阻断。`version=1.0` 保持原兼容路径。

所有时间值都是整数微秒。分段时长总和必须等于 `duration_us`，并保留已批准 Scene Plan 边界。每个正式资产都记录 SHA-256；口播和音乐还要记录实测时长、响度和 true peak。外部音乐还必须携带完整来源、授权、署名和获取来源信息。

Stage 5 runner 会原子发布整组产物。Gate 4 必须展示完整播放、分段播放、字幕时间、音乐来源和明确批准边界。自动检查通过只能证明技术完整性，不能证明人工听过发音或创意匹配。

Gate 4 发布前，验证每个音频资产可解码；实测时长在容差内；整数时间戳单调；响度和 true peak 已记录；静音不会截断语音；SRT 内容与已批准 Script 和 timings 完全一致；每个资产哈希是当前值；每条外部授权记录完整。任一失败都停止该阶段。交接给 Skill 4 前，重新比对正式视频/产品图片来源快照，并运行 `ponytail-review`。

### Legacy Job

- 中间产物：`audio/prepared/`
- 中间产物：`audio/music_candidates.json`
- Agent 决策：`audio/music_selection.json`
- `audio/segments/<segment_id>.wav`
- `audio/voice.wav`
- `audio/timings.json`
- `audio/word_timings.json`
- `audio/captions.srt`
- `audio/music_plan.json`
- `audio/audio_report.md`

`timings.json` 和 `music_plan.json` 必须符合各自 schema。
`timings.json` 是句段级时间轴；`word_timings.json` 是正式逐词时间轴，也是后续逐词高亮字幕的唯一事实源。逐词文件必须声明 `method=whisperx`、`formal_export_allowed=true`，并绑定当前正式口播与已批准脚本的 SHA-256。
上述七项正式文件作为一组原子发布：`voice.wav`、`segments/`、`timings.json`、`word_timings.json`、`captions.srt`、`music_plan.json`、`audio_report.md`。任何一项准备、校验或发布失败都保留上一组正式产物。

逐词对齐采用严格阻断：缺少配置、WhisperX 命令或模块失败、输出畸形、缺词/增词/乱序、索引不连续、低于最低置信度、时间不单调、越过对应句段、音频或脚本哈希不一致均不得正式导出；不生成 `proportional_estimate`，也不回退到估算时间。
情绪、强调词、句尾语调和节奏变化仍需 Gate 4 人工听审；技术校验只证明结构、时间、哈希和媒体边界成立。
每个音乐变体使用 Smart Remixer 的 `version_NNN` ID，并记录已验证源文件、SHA-256、源偏移和完整口播时长。Audio Builder 不混合该曲目；下游编辑器/混剪器可以执行这些参数。
Smart Remixer 会把非空音乐变体列表循环应用到请求的视频版本中，因此音频和视频变体数量不需要一致。

## 边界

- 生成媒体只能写入 Job 内；V2 staging 保持任务内，正式输出保持在 `artifacts/05_assets_audio/` 下。
- 将准备好的文件和候选元数据视为 `audio build` 的生成型只读输入。
- 不修改已批准脚本或音乐库文件。
- 不猜测时间戳。
- 不混合最终音乐/视频，也不设计最终字幕样式。
- 不移动已批准 Scene Plan 边界。语音偏短或偏长时，可以使用尾部静音或有边界的节奏调整，但不能截断单词。
- 不要仅凭解码、波形、ASR 或时间证据声称已通过人工听审。
