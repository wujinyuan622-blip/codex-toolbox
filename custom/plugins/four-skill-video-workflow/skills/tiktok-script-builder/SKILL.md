---
name: tiktok-script-builder
description: Use when a product job needs fact-bound TikTok narration, script variants, template selection, adaptive structure, or scripts/script.json.
---

# TikTok 脚本生成

## 职责

本 Skill 回答“应该说什么、每句话使用什么镜头、后续应如何表现”。它消费已批准 Product Intake 和 Skill 1 正式素材包，不重新扫描原始素材目录，也不重新分类全部镜头。

除结构和口播外，本 Skill 还负责语义节拍、主备镜头匹配、入选镜头精确复核和意图级创意交接。最终字体、坐标、像素幅度、动画曲线、转场插件、音效文件和混音参数属于 Skill 3/Skill 4。

## 工作流程

1. 找到产品任务目录。
2. 运行 `python3 -m tiktok_remix validate <job-dir>`。
3. 阅读 `references/input-output.md`，并通过 `inputs/skill1-input.json` 接收已审批、Schema/SHA-256 绑定的 Product Intake 和 Skill 1 正式交接包。
4. 运行 `python3 -m tiktok_remix scripts routes <job-dir>`；输入不完整、哈希失配或审批过期时停止。
5. 审核 `material_capability_summary.json`；它只统计 Gate 1-B 合格精确区间，并分开估算来源复用与精确区间复用压力。
6. 评估 `problem_sales`、`result_first`、`demo_first`、`proof_first`、`offer_first`、`ugc_story`、`comparison` 和 `listicle`；必要事实或素材缺失时排除对应结构。
7. `structure_routes.json` 固定记录全部 8 条路线的评估理由，并最多输出 3 个可行候选；未选定当前候选前不生成正式脚本。
8. 将人工选定的 `structure_id` 写入 `inputs/proposal.json`；新 V2 Job 不允许选择已排除或过期路线。旧 Job 才保留 `adaptive` 兼容路径。
9. 生成一个 `scripts/script.json`，初始 `approved: false`。
10. 只能使用 `product.md` 中声明的精确 `fact_NNN` 标识；不要改名或编造事实标识。
11. `role` 表示叙事目的，`material_category` 表示可用视觉分类，两者可以不同。
12. 运行 `python3 -m tiktok_remix scripts check <job-dir>`。
13. 修复除 `script is not approved` 以外的所有问题。
14. 和用户审核完整脚本。
15. 只有用户明确批准后，才设置 `approved: true`，然后重新运行检查器。
16. 只有检查器输出 `valid` 后，才交接。
17. Gate 2 批准后，把口播拆成约 12–18 个语义节拍；每个节点记录口播词组、画面任务、情绪任务、必须/禁止画面、商品可读性、景别和动作阶段。
18. 使用 Skill 1 的 `purpose_match_index.json` 和 `replacement_pools.json` 匹配主备镜头：主镜头完整优先，再降低跨视频复用，最后补备用镜头。不得为了去重使用语义错误素材。
19. 只对最终主镜头、备用镜头、冲突候选和低置信度候选提取精确首中尾帧及短预览复核；分类错误写入 `skill1_feedback.json`，不得静默改写 Skill 1 快照。
20. 为每个镜头记录运动、字幕强调、贴纸、动态特效、SFX 和转场的意图、对象、强度、触发点及避让要求；不决定最终软件参数。
21. Gate 2 批准后运行 Scene Plan 阶段；正式 Skill 1 输入会自动发布基准 Scene Plan、全部视频分镜、创意意图、素材匹配、复用报告和 Skill 1 反馈，不需要手工编写 `inputs/scene_plan.json`。
22. Gate 3 审核页使用固定单页审片矩阵：脚本项按行递增，每项同时并列口播、视频素材展示和附加审核内容；附加内容完整显示事实绑定、前后接、时间区间、声音锚点、情绪节奏、关键帧、特效、贴纸、口播方式和合规风险。页面不依赖逐镜跳转；未当前批准或交接不一致时，Skill 4 加载器会停止。

## 自适应规则

- 使用 3–7 个分段。
- 开头使用 Hook、Problem、Result 或 Proof。
- 包含 Product 或 Demo。
- 结尾使用 CTA。
- 总时长控制在目标时长的 10% 以内。
- 不要用自适应结构绕过缺失事实、合规规则、授权或用户批准。
- Product、Demo、Result 和 Proof 必须引用事实。修辞型 Hook、Problem 和已批准 CTA 文案可以使用空列表。

## 边界

- 旧 Job 保持 `<job-dir>/scripts/` 和 `inputs/scene_plan.json` 兼容入口；正式 V2 产物写入 `artifacts/03_script/` 和 `artifacts/04_scene_plan/`。
- 不修改产品事实或素材清单。
- 不生成音频或视频。
- 不重新扫描原始素材目录，不重新分类 Skill 1 的全部候选。
- 字幕意图只说明强调词、显示倾向和避让对象；最终字幕样式属于 Skill 4 `caption_motion`。
- SFX 意图只说明事件、触发点、能量和同步要求；真实音效资产属于 Skill 3，最终放置和混音属于 Skill 4。
- 贴纸、动态特效和转场意图不包含最终字体、精确坐标、像素幅度、动画曲线、插件或音量。
- 保持旧版 `scripts/script.json` 行为不变；正式 V2 Scene Plan 只在 Gate 2 当前批准后发布。
- 不把视觉审核或文字阅读当成验证结果；必须通过 CLI 检查器。

## 交接

返回结构判断、脚本路径、事实/措辞验证、语义节拍、主备镜头、多视频路线、创意意图、复用/缺口、Skill 1 反馈、Gate 2/Gate 3 和 Skill 4 交接完整性。
