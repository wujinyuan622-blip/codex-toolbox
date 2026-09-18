---
name: batch-video-remix
description: Batch-create vertical product videos from target audio tracks, hook clips, and ordered body-material groups; replace original audio, align video duration to each target audio, organize outputs, generate contact sheets, and verify count, dimensions, audio presence, and duration. Use when the user asks to 批量剪辑、音轨同步、混剪带货视频、10个音频乘10个开头、生成竖屏成片、检查批量视频，or wants to reproduce the referenced Codex/FFmpeg workflow.
---

# Batch Video Remix

Build and run a deterministic FFmpeg pipeline. Treat Codex as the operator and
the bundled Python script as the rendering engine.

## Workflow

1. Locate `ffmpeg` and `ffprobe`. Stop with a plain-language installation hint
   if either command is missing.
2. Initialize a job folder:

   ```bash
   python3 scripts/video_batch.py init /absolute/path/to/job
   ```

3. Ask the user to place files according to
   [小白使用说明.md](references/小白使用说明.md). Never modify source media.
4. Inspect the plan before rendering:

   ```bash
   python3 scripts/video_batch.py plan /absolute/path/to/job
   ```

5. Start with one sample:

   ```bash
   python3 scripts/video_batch.py render /absolute/path/to/job --limit 1
   python3 scripts/video_batch.py verify /absolute/path/to/job
   ```

6. Let the user inspect the sample. Then render all combinations:

   ```bash
   python3 scripts/video_batch.py render /absolute/path/to/job --resume
   python3 scripts/video_batch.py verify /absolute/path/to/job --preview
   ```

7. Report successful count, failures, output path, duration tolerance, and
   preview path. Do not claim editing quality merely because validation passes.

## Input contract

- `inputs/audio/`: one target narration/music track per group.
- `inputs/hooks/`: opening clips. Every audio is combined with every hook.
- `inputs/body/01/`, `02/`, ...: ordered body groups. Choose one candidate from
  each group, then cycle the order until the target audio duration is filled.
- `config.json`: output size, clip lengths, slight speed range, quality, and
  worker count.

If body media is placed directly in `inputs/body/`, treat each naturally sorted
file as one ordered group.

## Editing rules

- Remove all source-video audio.
- Use only the target audio as the final sound track.
- Crop to vertical while preserving aspect ratio; never stretch people or
  products.
- Keep body-group order stable. Vary candidate selection, source offsets, and
  slight speed only for normal editing variety.
- Use a stable random seed so failed jobs can be reproduced and resumed.
- Do not implement frame corruption, fingerprint evasion, or transformations
  intended to bypass platform duplicate detection.

## Validation meaning

The verifier checks technical correctness: expected count, video/audio streams,
resolution, and duration alignment. It does not prove natural cuts, semantic
matching, sales performance, or platform acceptance. Always recommend watching
at least one result per audio group before publishing.

For architecture and troubleshooting, read
[技术框架.md](references/技术框架.md).

