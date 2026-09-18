# 脚本模块契约

## 产品信息格式

```markdown
# 产品名称

## 事实
- fact_001: 有依据的事实陈述。

## 允许声明
- 允许使用的表述。

## 禁用声明
- 禁止使用的表述

## CTA
- 已批准的行动号召。
```

每个分段的 `fact_refs` 都必须保持事实标识不变。
Product、Demo、Result 和 Proof 分段必须引用事实。修辞型 Hook、Problem 和已批准 CTA 文案可以使用空列表。

## 素材输入

只读取 Skill 1 已批准正式素材包中 `eligible_for_downstream=true` 的镜头。使用 `purpose_match_index.json` 按用途、部位、动作、阶段、商品身份、可读性、景别和风险检索，并使用 `replacement_pools.json` 寻找同语境替换；不得重新扫描原始素材目录。

脚本事实只来自已批准 Product Intake。素材决定“适合怎样说、是否有画面支持”，不能从视频画面反推新的商品功效事实。脚本角色不要求使用同名素材分类，例如 CTA 可以使用 Product 商品英雄镜头。

## 固定模板

| 模板 | 角色顺序 |
|---|---|
| `problem_sales` | Hook → Problem → Product → Demo → CTA |
| `result_first` | Result → Problem → Product → Demo → CTA |
| `demo_first` | Hook → Demo → Product → CTA |
| `proof_first` | Proof → Problem → Product → Demo → CTA |
| `offer_first` | Offer → Product → Demo → CTA |
| `ugc_story` | Hook → Problem → Product → Demo → CTA |
| `comparison` | Hook → Problem → Product → Proof → CTA |
| `listicle` | Hook → Product → Demo → CTA |

新 V2 Job 先核验 Skill 1 交接哈希，再从 Gate 1-B 合格精确区间生成素材能力摘要，评估全部 8 个模板，最多输出 3 个当前可行候选。脚本只能使用人工选定且仍在候选列表中的结构。

旧 Job 中的 `ugc`、`adaptive` 和 `Problem → Product → Demo → Result → CTA` 仍保留兼容检查，但不作为新 V2 Job 的路由候选。

## 正式输出

写入一个 `scripts/script.json`：

```json
{
  "version": "1.0",
  "script_id": "script_001",
  "template": "adaptive",
  "template_reason": "The 10-second target cannot support five useful segments.",
  "language": "en-US",
  "target_duration": 10,
  "approved": false,
  "segments": [
    {
      "segment_id": "seg_001",
      "role": "Hook",
      "text": "A shorter wash routine starts here.",
      "material_category": "Demo",
      "target_duration": 3,
      "highlight_text": "A shorter wash routine",
      "fact_refs": ["fact_001"]
    },
    {
      "segment_id": "seg_002",
      "role": "Demo",
      "text": "Apply it to wet hair.",
      "material_category": "Demo",
      "target_duration": 4,
      "highlight_text": "Apply to wet hair",
      "fact_refs": ["fact_001"]
    },
    {
      "segment_id": "seg_003",
      "role": "CTA",
      "text": "Learn more today.",
      "material_category": "Product",
      "target_duration": 3,
      "highlight_text": "Learn more",
      "fact_refs": []
    }
  ]
}
```

固定模板使用空的 `template_reason`。自适应脚本必须写明具体原因。

## 验证

运行：

```bash
python3 -m tiktok_remix scripts check <job-dir>
```

检查器会验证结构、角色顺序、自适应约束、精确事实引用、禁用措辞、时长、素材可用性、分段唯一性和批准状态，并写入 `scripts/script_report.md`。

## 边界

- 不编造产品事实、价格、证明、使用说明或事实 ID。
- 不生成音频，也不选择最终片段。
- 缺少输入时报告问题，不猜测。

## V2 Scene Plan 交接

Gate 2 当前批准后，正式 Skill 1 交接路径由 Stage 4 runner 直接生成六份同 revision 产物；旧 Job 才继续读取 `<job-dir>/inputs/scene_plan.json`。

每个场景必须包含这五类绑定：

- `script_id`、当前整数 `script_revision`、`segment_id`，以及与已批准正式脚本完全一致的 `fact_refs`；
- 来自生产清单的 `candidate_id` 和 `source_id`，绝不能是参考 ID；
- 该候选内以整数微秒表示的 `source_range.start_us` 和 `source_range.end_us`；
- 具体的 `visible_action`；
- 带 `kind`、`cue` 和绝对 `at_us` 的 `sound_anchor`。

还要提供连续的 `timeline_range`、`transition`、`keyframes`、`effects`、`stickers`、`voice_delivery`、`compliance_risks` 和 `emotional_rhythm`。没有 speed 字段时，`source_range` 和 `timeline_range` 必须时长相同；声音/关键帧时间戳必须位于 `[start_us, end_us)` 内，每个 sticker 必须不晚于场景时间线结束。场景范围必须覆盖每个脚本分段，并精确等于脚本目标时长。Gate 3 会渲染可点击时间线、任务内联系表预览、入点/出点交接、声音锚点、节奏、关键帧、效果和 sticker，供人工批准。

## 多视频分镜和创意意图

已发布并按 Schema、输入 revision 和 SHA-256 校验：

- `variant_scene_plans.json`：全部请求视频的正式主备镜头和独立视觉路线；
- `creative_intent.json`：每镜头的运动、字幕强调、贴纸、动态特效、SFX、转场、情绪节奏和避让要求；
- `material_matching.json`：精确候选/来源/区间和匹配理由；
- `reuse_report.json`：精确区间、候选和来源复用；
- `skill1_feedback.json`：错误分类与当前语境不适用的区别。

### 意图级与参数级边界

Skill 2 必须写明：

- 哪个口播词需要强调、为什么强调、字幕应避让什么；
- 贴纸类型、叙事目的、锚定对象、触发词和视觉优先级；
- 特效目的、作用对象、强度、触发点和禁止效果；
- SFX 事件、动作阶段、相对落点、能量和口播避让；
- 转场的语义关系、倾向、强度和是否需要配套 SFX；
- 镜头运动、主体锚点、推荐速度和商品可读性约束。

Skill 2 不写最终字体、字号、颜色、精确坐标、像素幅度、关键帧曲线、插件、音效文件和音量。Skill 3 负责正式音频资产；Skill 4 负责把意图映射为可执行参数。Skill 4 不应再次分析脚本来决定创意目的。
