# 动态贴纸预设库

本目录保存 Smart Remixer 包装阶段可复用的贴纸素材与调用信息。`catalog.json` 是场景检索入口，每个预设目录内的 `preset.json` 是该贴纸的事实源。

## 目录框架

```text
sticker-presets/
├── catalog.json                         # 按场景检索的总索引
└── recommend/
    └── winking-double-down/
        ├── preset.json                  # 动画、位置、场景和校验信息
        ├── face.png                     # 透明分层素材
        ├── hand-left.png
        ├── hand-right.png
        ├── sticker.png                  # 透明静态合成图
        ├── preview-alpha.mov            # 可叠加到视频的透明 Alpha 动画
        └── preview.mp4                  # 9:16 独立审核视频
```

后续预设按功能建立一级分类，例如 `atmosphere`、`recommend`、`annotation`、`transition`、`interaction`、`offer` 和 `cta`。每个预设至少保存 `preset.json`、透明静态图、透明 Alpha 视频和审核视频；需要可调局部动画时再保存分层 PNG。

## 包装时怎么调用

1. 场景分析先提供角色、语义意图、开始/结束时间、转场或强调事件、代表帧和可用锚点。
2. `plan_sticker` 用 `scene_rules` 筛选预设，用 `duration_policy` 计算实际时长、速度和循环次数，再从默认/备用锚点中选择可用位置。
3. 决策先保留为 `review_status: pending`，人工 Gate 通过后才允许写入包装时间线。
4. 当前仍可把 `preview-alpha.mov` 手动导入 FFmpeg、CapCut 或剪映；`preview.mp4` 只用于审核，`sticker.png` 用于静态叠加，分层 PNG 用于重新渲染动画。

审核视频的 3 秒画布时长不是成片固定使用时长。预设可采用 `loopable`（按完整周期循环）、`one_shot`（在转场/强调事件播放一次）或 `scene_bound`（随镜头区间）三种策略。

## 当前边界

- 已支持：素材保存、哈希校验、场景角色/语义匹配、弹性时长解析、位置回退和待审核决策。
- 尚未实现：代表帧视觉分析，以及 Gate 通过后自动生成贴纸时间线片段。
- 未验证：CapCut / 剪映中的原生关键帧可编辑性。Alpha 视频导入不等于原生动画已验证。
