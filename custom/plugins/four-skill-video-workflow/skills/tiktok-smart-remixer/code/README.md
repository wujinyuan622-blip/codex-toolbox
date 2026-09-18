# 智能混剪代码目录规则

本目录是 `tiktok-smart-remixer` 的专属实现位置。

当前 Smart Remixer 运行实现是：

- `skills/tiktok-smart-remixer/code/remixer.py`
- `skills/tiktok-smart-remixer/code/render.py`
- `skills/tiktok-smart-remixer/code/packaging.py`
- `skills/tiktok-smart-remixer/code/editor_handoff.py`
- `skills/tiktok-smart-remixer/code/jianying_ui.py`

旧入口仍保留为兼容层：

- `tiktok_remix/remixer.py`
- `tiktok_remix/render.py`
- `tiktok_remix/packaging.py`
- `tiktok_remix/editor_handoff.py`
- `tiktok_remix/jianying_ui.py`
- `python3 -m tiktok_remix remix ...`

兼容层必须确保 CLI、导入路径和测试行为不变。

## 可放入本目录

- 只服务混剪规划、时间线、渲染、QC、包装实验、CapCut/剪映交接和真实证据校验的逻辑。

## 不放入本目录

- Job 初始化和校验；
- 素材标准化；
- 脚本生成；
- 音频生成；
- 多个 Skill 共用的 IO、schema、哈希和 FFmpeg 工具。

## 证据边界

- CapCut / 剪映草稿是交接目标，不是核心状态。
- 不把 FFmpeg 粗剪、HyperFrames 预览或编辑器草稿当成唯一事实源。
- 不伪造 GUI 证据；未真实执行或未获授权代理确认时，只能说“已生成交接包/待人工验证”。
