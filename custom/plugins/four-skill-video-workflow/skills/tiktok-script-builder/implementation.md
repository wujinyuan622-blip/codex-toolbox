# 脚本生成实现索引

## 本 Skill 负责

- 基于产品事实、合规边界和素材分类生成分段口播脚本；
- 根据正式镜头容量判断固定模板或自适应结构；
- 检查事实引用、禁用措辞、时长和素材分类可用性；
- 将口播拆成语义节拍；
- 通过 Skill 1 语义索引匹配并精确复核主备镜头；
- 输出意图级字幕、贴纸、动态特效、SFX、转场和镜头运动交接；
- 输出可供音频阶段和混剪阶段使用的结构化脚本与 Scene Plan。

## 专属代码

- `skills/tiktok-script-builder/code/scripts.py`：脚本加载、结构校验、模板规则、事实引用检查和报告。
- `skills/tiktok-script-builder/code/README.md`：专属代码目录规则和兼容入口说明。

## 共用依赖

- `tiktok_remix/framework.py`：任务目录校验和 Skill 1 正式交接哈希核验。
- `tiktok_remix/proposal.py`：素材能力摘要、8 条结构路线评估和 Stage 2 发布。
- `tiktok_remix/__main__.py`：统一 CLI 入口。
- `schemas/script.schema.json`：脚本格式约束。
- `materials/materials.json`：上游素材清单。
- Skill 1 目标索引：`purpose_match_index.json`、`replacement_pools.json`、`material_coverage.json`、`material_gap_report.json`。

## 输入文件

- `product.md`
- `materials/materials.json`
- `scripts/script.json`

V2 正式输入由 `inputs/skill1-input.json` 和 `artifacts/01_research/skill1_handoff.json` 绑定，包括：

- `artifacts/01_research/asset_classification.json`
- `artifacts/01_research/shot_manifest.json`
- `artifacts/01_research/selection.json`
- `artifacts/01_research/purpose_match_index.json`
- `artifacts/01_research/replacement_pools.json`
- `artifacts/01_research/material_coverage.json`
- `artifacts/01_research/material_gap_report.json`
- `artifacts/01_research/product_facts_ref.json`

## 输出文件

- `scripts/script.json`
- `scripts/script_report.md`

已实现的 V2 Stage 2 输出：

- `artifacts/02_proposal/material_capability_summary.json`
- `artifacts/02_proposal/structure_routes.json`
- `artifacts/02_proposal/proposal.json`

已实现的 V2 Stage 3 / Stage 4 输出：

- `artifacts/03_script/script.json`
- `artifacts/03_script/fact_ledger.json`
- `artifacts/03_script/script_violation_report.json`
- `artifacts/04_scene_plan/scene_plan.json`
- `artifacts/04_scene_plan/variant_scene_plans.json`
- `artifacts/04_scene_plan/creative_intent.json`
- `artifacts/04_scene_plan/material_matching.json`
- `artifacts/04_scene_plan/reuse_report.json`
- `artifacts/04_scene_plan/skill1_feedback.json`

`tiktok_remix/scene_plan.py` 负责语义节拍、全候选检索、全局复用统计、六份 Stage 4 产物发布和 Skill 4 只读交接校验。

`tiktok_remix/review.py` 复用同一固定 Gate 3 单页矩阵渲染全部 Job：脚本项按行、每个镜头的素材与附加审核字段左右并列。后续成功且验证通过的检查点会覆盖同阶段历史错误的当前风险展示，但保留原错误文件作为审计证据。

## CLI 命令

```bash
python3 -m tiktok_remix validate <job-dir>
python3 -m tiktok_remix scripts routes <job-dir>
python3 -m tiktok_remix scripts check <job-dir>
```

## 测试文件

- `tests/test_scripts.py`
- `tests/test_skill2_scene_package.py`
- `tests/test_scene_plan.py`

## 测试归属

Focused tests：

- `tests/test_scripts.py`：脚本结构、模板顺序、事实引用、禁用词、素材分类可用性、CLI 和迁移契约。

Supporting regression tests：

- `tests/test_audio.py`：验证音频阶段继续消费已批准脚本和分段文本。
- `tests/test_remixer.py`：验证混剪阶段继续消费脚本片段、素材类别和正式输入指纹。

Project-level checks：

- `python3 -m unittest discover -s tests -p 'test_*.py'`

## 不负责的边界

- 不修改产品事实；
- 不重新扫描原始素材或重新分类全部镜头；
- 不生成最终字体、坐标、像素幅度、动画曲线、转场插件、音效文件或混音参数；
- 不生成口播、字幕、时间线或成片；
- 不把文字审核当成 CLI 校验通过。

## 兼容规则

当前运行事实源已迁移到 `skills/tiktok-script-builder/code/scripts.py`。

旧入口 `tiktok_remix/scripts.py` 保留为兼容层，只负责加载并转发 Skill 目录下的运行实现；`python3 -m tiktok_remix scripts ...`、旧 Python import 和既有测试路径必须保持不变。
