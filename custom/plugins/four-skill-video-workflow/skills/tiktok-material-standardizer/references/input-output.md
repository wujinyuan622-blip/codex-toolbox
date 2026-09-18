# 素材模块契约

## 正式 V2 入口

新 V2 任务运行 `workflow start <job-dir>`；只有所需人工 Gate 批准后，才运行 `workflow resume <job-dir>`。新契约模式通过 `inputs/skill1-input.json` 绑定 `product_intake.json`、生产 manifest 和参考 manifest；所有内容、Schema 与 Gate 0 审核页都做 SHA-256 校验。旧 Job 没有该绑定文件时继续走兼容入口。

## 输入

- 产品任务目录
- 已批准 Product Intake：商品事实、声明规则、产品图证据和版本哈希
- `inputs/skill1-input.json`、`inputs/product_intake.json`、`inputs/product_facts.json`、`inputs/claim_policy.json`
- 原始生产视频、图片、音频和剪辑辅助文件
- `inputs/manifest.json`
- 可选 `inputs/manifest.json.extensions.asset_observations`：按 `source_id` 提交整条素材的可见摘要、主辅分类、商品身份、动作、部位、文字覆盖、风险和是否继续切镜；缺少视觉观察时必须进入 `manual_review`。
- 可选 `inputs/manifest.json.extensions.shot_boundaries_us`：按 `source_id` 提交严格递增的整数微秒切分点；未提交时继续使用现有受限分段。
- 可选 `inputs/manifest.json.extensions.shot_observations`：按 `source_id:start_us:end_us` 提交逐镜头商品身份、用途、动作、部位、阶段、景别、构图、裁切、文字、风险、质量、边界和可见证据；缺少观察时镜头只能进入 `manual_only`。
- 目标格式：9:16、1080×1920、30 fps

## 输出

- `artifacts/01_research/preflight.json`
- `artifacts/01_research/product_facts.json`
- `artifacts/01_research/materials.json`
- `reviews/gate_01/materials/<candidate>.jpg`
- `reviews/gate_01/index.html`

阶段 3 已实现输出：

- `artifacts/01_research/asset_classification.json`：整条素材事实和是否继续切镜；
- `artifacts/01_research/classified_library/index.json`：分类索引；
- `artifacts/01_research/classified_library/<category>/...`：指向源文件的只读符号链接视图。

阶段 4 已实现输出：

- `artifacts/01_research/shot_manifest.json`：精确镜头事实；
- `artifacts/01_research/purpose_match_index.json`：组合语义检索；
- `artifacts/01_research/replacement_pools.json`：同语境替换池；
- `artifacts/01_research/material_coverage.json`：实际合格容量；
- `artifacts/01_research/material_gap_report.json`：缺口；

阶段 5 已实现输出：

- `reviews/gate_01/gate_1a.html`：整条素材分类与是否继续处理审核；
- `reviews/gate_01/gate_1b.html`：源上下文、首中尾帧、短预览、精确分类、替换池与缺口审核；
- `state/skill1_reviews/gate_1a.json`、`gate_1b.json`：审核页、决策和产物 SHA-256 绑定；
- `artifacts/01_research/selection.json`：Gate 1-B 人工采用与下游资格；
- `artifacts/01_research/materials.json`：兼容汇总入口；
- `artifacts/01_research/product_facts_ref.json`、`source_manifest.json`、`evidence/source_integrity.json`；
- `artifacts/01_research/skill1_handoff.json`：逐文件 Schema、版本、生成时间与 SHA-256 交接清单。

阶段 4 的全部镜头保持 `eligible_for_downstream=false`；Gate 1-A 和 Gate 1-B 均为当前哈希状态且正式素材包校验通过后，正式 Gate 1 才允许批准。

Skill 1 v2 的候选记录还要包含四层判断：`product_identity`、`purpose`、`risk`、`adoption`。其中 `adoption=manual_only` 的镜头不得进入下游正式素材选择，除非 Gate 1 有对应人工批准。

整条素材分类和精确镜头分类必须分开保存。整条素材事实不能代替精确镜头事实；同一源文件可以同时包含目标商品、其他商品和无商品痛点镜头。

Gate 1-A（整条素材分类）和 Gate 1-B（精确镜头及下游资格）是正式 `gate_01` 内部审核节点，不增加新的 workflow Gate 编号。

`inputs/skill1-input.json` 存在时，`brief.json` 不得再携带 `facts` 或 `claim_authorizations`。Product Intake、商品事实、声明策略、产品图、生产 manifest、参考 manifest、审核页或对应 Schema 任一内容变化，都会改变 Research 输入指纹并使旧 checkpoint 失效。

正式 V2 `artifacts/01_research/materials.json` 遵循任务内快照 `artifacts/01_research/schemas/materials-v2.schema.json`，该文件是 checkpoint 验证依据。

## 边界

- 永不修改或删除原始媒体。
- 不复制完整原媒体创建分类文件夹；分类视图使用 Job 内符号链接或索引。
- Research 记录源文件、场景、联系表和选择资格。Codex 从真实帧中填写可见用途、标签、风险和质量证据。
- 产品不匹配的素材不可用。无产品但语义有用的 Problem/Demo/Result/Hair Texture 素材仍可供人工审核。脱发是困扰点，绝不是产品证明。
- 低质量候选仍保留记录；正式纳入是单独决策。标准化片段是工作副本，不复制完整原始文件。
- 不写脚本、音频、时间线或最终视频。缺少分类时报告问题，不编造素材。
- Skill 2 只消费已批准正式索引；其分类反馈进入下一 Skill 1 revision，不修改当前快照。

## 正式 V2 候选结构

```json
{
  "candidate_id": "candidate_001",
  "source_file": "demo.mov",
  "start_us": 0,
  "end_us": 3200000,
  "contact_sheet": "reviews/gate_01/materials/candidate_0123456789abcdef.jpg",
  "primary_use": "Demo",
  "tags": ["Product"],
  "visible_reasons": ["Approved pump bottle and foam visible"],
  "quality_score": 84,
  "priority": "high",
  "risk_labels": ["claim_not_authorized"],
  "selection_status": "pending_review"
}
```

旧版 `selection.json` 的 category/licensed/crop 字段只属于兼容 `materials` 命令。

竖屏片段保持 `crop.mode: "center"`；`focal_x` 和裁切置信度可以保持为 null。
