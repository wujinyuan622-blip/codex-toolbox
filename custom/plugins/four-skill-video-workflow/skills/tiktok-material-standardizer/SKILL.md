---
name: tiktok-material-standardizer
description: Use when a TikTok product remix needs source normalization, visual classification, shot cutting, crop checks, quality review, or reusable materials.json clips.
---

# TikTok 素材标准化

## 职责

本 Skill 回答“生产素材里有什么、哪些精确镜头能供下游使用”。商品身份、事实、允许声明和禁止声明由 Gate 0 Product Intake 先行确认；本 Skill 不通过生产视频反推或扩展商品功效事实。

处理分为两层：

1. 整条素材分类：理解完整文件的主体、场景、商品身份和是否值得继续切镜，并生成 Job 内 `classified_library/` 符号链接/索引视图；
2. 精确镜头分类：切分时间窗口，记录动作、部位、阶段、商品身份、可读性、景别、风险、采用状态和下游语义索引。

## 工作流程

1. 找到 V2 产品任务目录，并运行 `python3 -m tiktok_remix validate <job-dir>`。
2. 验证 Gate 0 Product Intake 已批准且哈希属于当前 Job；如果任务结构或事实交接无效，停止。所有原始媒体文件只读处理。
3. 阅读 `references/input-output.md` 和 `references/categories.md`。
4. 通过 `workflow start` 启动正式 V2 入口；如果 Gate 已批准，则用 `workflow resume`。该流程会验证生产清单、隔离参考素材、写入 Research 产物，并停在 Gate 1。不要把参考媒体当成生产候选素材。
5. 如果缺少 FFprobe 或 FFmpeg，停止；单个源文件失败要保留在报告中。
6. 先按完整素材的可见内容写入 `asset_classification.json`：记录整体摘要、主体、场景、商品身份、身体部位、主要动作、风险、分类置信度和是否继续切镜。文件夹和文件名只能作为兜底证据。
7. 在 Job 内生成 `classified_library/` 符号链接/索引视图；一个源文件可以进入多个语义目录，但不得移动、复制或改名原媒体。
8. 整条素材分类通过 Gate 1-A 内部审核后，再切分精确镜头并生成首帧、中间帧、结束帧和短预览。Gate 1-A 当前属于正式 `gate_01` 的内部节点，不是已实现的新 workflow Gate。
9. 按四层契约记录每个精确时间窗口：
   - `product_identity`：`target`、`other`、`none`、`ambiguous`，附置信度和可见证据；
   - `purpose`：主用途、辅助用途、细分用途、身体部位、动作和脚本位置；
   - `risk`：风险等级、触发原因、允许表达范围；
   - `adoption`：`eligible`、`eligible_with_risk`、`manual_only`、`ineligible`。
10. 对每个候选素材继续记录：
   - `suggested_category`：来自 `references/categories.md` 的一个分类；
   - `category_confidence`：0 到 1 的数字；
   - `tags`：简短的可见内容标签；
   - `quality_score`：按下方评分规则给 0 到 100 的整数；
   - `quality_issues`：只记录可见问题；
   - 横屏素材的 `crop.focal_x`：主体中心位置，左边缘为 0，右边缘为 1；
   - 横屏素材的 `crop.confidence`、`crop.review_required` 和 `crop.approved`。
11. 已有关键词建议只能作为兜底参考。确认其他商品的“商品可见窗口”不可进入本商品 Product/Demo；同一源视频中没有产品的疼痛/问题窗口仍可保留。疼痛、部位和原理画面默认是 `eligible_with_risk` 或 `manual_only`，不因医疗视觉风格自动删除。
12. 成分、评论、对比和无法确认商品身份的窗口默认 `manual_only`，不得直接作为事实、证书或功效证明。
13. 横屏联系表按以下规则处理：
   - 取三帧里主体水平中心的中位数；
   - 只有主体稳定、适合 9:16 裁切、置信度至少 0.75 时，才设为 `review_required: false`；
   - 否则设为 `review_required: true`，不要替用户批准。
14. 生成语义检索索引、同语境替换池、素材覆盖和缺口报告。检索必须支持用途、部位、动作、阶段、商品身份、品牌/品名可读性、景别和风险组合条件，不得只返回 Hook/Product/Demo 大类。
15. 在 Gate 1-B 内部审核精确镜头、下游资格、替换池和缺口；Gate 1-B 当前仍绑定正式 `gate_01`。只有 `selection_status=adopted`、`adopted=true`、`eligible_for_downstream=true` 同时成立的镜头才可交给下游；待审核、未采用和仅人工候选一律 fail-closed。
16. 发布正式素材包：`asset_classification.json`、`shot_manifest.json`、`selection.json`、`materials.json`、`purpose_match_index.json`、`replacement_pools.json`、`material_coverage.json`、`material_gap_report.json` 和源完整性证据。
17. 下游工作开始前，用户必须批准正式 Gate 1。
18. 旧版 `materials scan/prepare/build/check` 命令只作为调试/兼容入口；不要用它们绕过 V2 workflow Gate。

Skill 1 v2 的可复用实现位于 `tiktok_remix/material_standardizer_v2.py`；用户校准案例应放在独立的 `calibration_cases`/fixture 文件中，不要把单次镜头编号继续硬编码到分类器。

## 质量评分

- 清晰度：0–25。
- 产品或主体可见度：0–25。
- 构图与 9:16 裁切适配：0–20。
- 光线和颜色：0–15。
- 干净程度，包括黑帧、遮挡、不可用水印：0–15。
- 70–100 推荐使用；50–69 需要审核；低于 50 通常拒绝，除非用户明确批准。

## 规则

- 损坏、重复、未授权、有裁切风险或不适合的素材只记录，不删除。
- 只有横屏主体稳定且审核数据有效时，才自动按主体裁切。
- 只写入当前任务目录。
- 保留所有候选素材记录；正式纳入是单独决策。不要把脱发困扰画面说成生发证明，不要推断族裔，也不要编造专家背书。
- 只有片段存在于正式 Research 产物且相关检查通过时，才声称片段已构建。
- Skill 2 的 `skill1_feedback.json` 只能进入下一 revision 的复核队列，不能静默修改当前已批准素材包。
- `asset_classification.json`、`classified_library/`、`shot_manifest.json`、语义索引、替换池和覆盖/缺口报告已有 Schema、Research 运行器和测试。
- Gate 1-A / Gate 1-B 审核页、哈希绑定的人工决策、正式素材包和正式 Gate 1 前置校验已经实现；任一内部审核或产物失效后必须重新审核和封装。

## 交接

返回整条素材分类、精确镜头、已采用/限制/人工/拒绝数量、裁切审核、替换池容量、素材缺口、源完整性和正式输出路径摘要。直接下游是 `tiktok-script-builder`，最终混剪下游是 `tiktok-smart-remixer`。
