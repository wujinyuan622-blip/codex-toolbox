---
name: tiktok-audio-builder
description: Use when a TikTok product remix needs local voiceover, captions, licensed music, exact segment timing, or Gate 4 audio review.
---

# TikTok 音频生成

## 工作流程

1. 找到产品任务目录并运行：

```bash
python3 -m tiktok_remix validate <job-dir>
python3 -m tiktok_remix scripts check <job-dir>
```

2. 除非 `scripts/script.json` 已批准且有效，否则停止。
3. 阅读：
   - `references/input-output.md`;
   - `references/music-matching.md`;
   - 外部搜索前阅读 `references/licensing.md`。
4. 必须有 `templates/audio.json`。只使用其中锁定的本地 TTS 命令；不要调用 ChatCut 或付费生成 API。记录命令、模型、声音、语言、速度和输出 SHA-256。
5. 准备口播和已验证的候选音乐交接文件：

```bash
python3 -m tiktok_remix audio prepare <job-dir> --music-library <music-library>
```

   只有脚本和所有口播设置指纹一致，且每个已准备 WAV 仍匹配保存的 SHA-256 时，重复运行才复用 `audio/prepared/`。
6. 阅读 `audio/music_candidates.json`。按 `references/music-matching.md` 的约束，把脚本转换成 `brief`。
7. 在判断创意匹配前，先应用授权、纯音乐、时长和避开标签等硬过滤。
8. 对符合条件的本地音乐打 0 到 100 分。每个分数都用一句具体理由说明，依据包括脚本情绪、能量、节奏、产品语境、Hook 或 CTA。
9. 写入带 brief 和排序的 `audio/music_selection.json`。
10. 如果没有本地音乐达到 70 分且允许外部搜索：
    - 搜索匹配 brief 的纯音乐；
    - 只接受 `references/licensing.md` 允许的授权；
    - 下载到 `audio/music/external/`；
    - 创建带来源和 SHA-256 的 `audio/music/external/music.json`；
    - 用该目录作为音乐库。
11. 对 V2 Job，把已审核候选写入 `inputs/audio_plan.json`，使用整数微秒和精确的已批准 Scene Plan 槽位。然后通过已注册的 Stage 5 runner API 发布：

```python
from pathlib import Path
from tiktok_remix.audio import run_audio_stage
from tiktok_remix.workflow import resume

resume(Path("<job-dir>"), stage_runners={"05_assets_audio": run_audio_stage})
```

    只有旧版 Job 才使用 `audio build`：

```bash
python3 -m tiktok_remix audio build <job-dir>
python3 -m tiktok_remix audio check <job-dir>
```

    Legacy 多音色批次继续复用上述单音色引擎：

```bash
python3 -m tiktok_remix audio voices plan <batch-job>
python3 -m tiktok_remix audio voices run <batch-job> --music-library <music-library>
python3 -m tiktok_remix audio voices check <batch-job>
python3 -m tiktok_remix audio voices handoff <batch-job>
```

    `plan` 只锁定候选和子 Job；`run` 串行执行、在技术失败时补位，并在完成时写入待听审的技术矩阵和 Gate 4 页面；`check` 只读复核。人工明确批准当前 Gate 4 并写入绑定当前哈希的 `decision.json` 后，才运行 `handoff` 生成正式交接；命令不会创建或推断审批。`target_count` 缺省为 `5`，可由显式正整数覆盖；`1` 即退化为单音色。计划支持 lock、exclude、preferred/replacement 和固定 seed。

12. 如果解码、时长、单调时间、响度、true-peak、静音、SRT 内容、资产哈希或授权检查任一报错，停止。
13. 在 `reviews/gate_04/index.html` 中检查并试听完整口播、分段音频、字幕时间和选中音乐。自动解码、时长、响度和哈希检查不能替代人工听审。
14. 重新比对正式视频和产品图片 SHA-256 快照，然后运行 `ponytail-review`。代码、媒体、授权、来源完整性和听审证据通过前，不要请求 Skill 4；如果听审是代理批准，必须明确带着这个限制继续。

## Agent 规则

- 每个脚本分段合成一个 WAV，让时间来自实测音频。
- 多音色的每条口播都独立执行 TTS、WhisperX、响度处理、时间轴和 `audio check`，不共用逐词时间轴。
- `adaptive_total` 只接受 Gate 3 已批准且与脚本一致的 30–50 秒精确总时长；配置用整数微秒保存，输入可用小数秒表达。每个音色可独立适配 speed、停顿和节奏，但不得改写文案、词序、批准镜头边界或总时长。
- 环境阻断不淘汰音色、不消耗候补；只有当前脚本/模板下的技术失败才启用下一候补。
- 候补耗尽仍不足 `target_count` 时，不进入现有 Gate 4；密度失败必须保留结构化证据，并按结果建议 `reopen_gate_02` 或 `reopen_gate_03`。不得自动改稿或改镜头。
- 在每个已批准 Scene Plan 槽位内补静音或做最小语速调整；绝不移动分段边界，也不截断单词来硬塞时长。
- 批量视频变体共用同一套口播和时间输出。
- 不要推断未标注音乐“听起来合适”；必须依据已验证清单或来源页元数据判断。
- 永远不要给未通过硬过滤的音乐排序。
- 不要手动编辑 `audio/prepared/` 或 `audio/music_candidates.json`。
- 不要编造授权、作者、BPM、情绪或来源 URL。
- 外部音乐必须记录标题、作者、授权和授权 URL、来源页、直接下载 URL、获取时间、署名和 SHA-256。
- 本地音乐库文件保持只读。
- 外部找到的音乐保持在当前任务内，直到用户决定提升为公共资源。
- 如果没有找到已授权音乐，除非 `music_required` 为 true，否则生成纯口播结果。
- 不选择视频片段，也不混合最终视频。
- 多音色仍使用现有 Gate 4，不新增 Gate；当前不包含 BGM 随机化或自动发布。
- 如果没有人工听审，不要声称听审已发生。controller 只能在用户明确授权下代理批准，并且必须在 Gate 4 中保留主观节奏、发音和音乐匹配的边界。

## 交接

返回 Audio Plan、资产清单、时间、字幕、Gate 4 和验证路径；总结 TTS 指纹、选中音乐、外部来源、槽位调整、技术检查，以及任何未验证的听审判断。
