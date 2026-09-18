# 音频生成代码目录规则

本目录是 `tiktok-audio-builder` 的专属实现位置。

当前运行实现是：

- `skills/tiktok-audio-builder/code/audio.py`

旧入口仍保留为兼容层：

- `tiktok_remix/audio.py`
- `python3 -m tiktok_remix audio ...`

兼容层必须确保 CLI、导入路径和测试行为不变。

## 可放入本目录

- 只服务本地 TTS、口播分段、字幕时间、音乐候选、音乐计划和音频报告的逻辑。

## 不放入本目录

- Job 初始化和校验；
- 视频选镜头；
- FFmpeg 通用封装；
- 最终视频混合、包装样式或编辑器交接。
