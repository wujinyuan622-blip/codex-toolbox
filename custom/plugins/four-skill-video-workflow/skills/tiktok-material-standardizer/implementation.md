# 素材标准化实现索引

## 本 Skill 负责

- 接收已批准 Product Intake 和只读生产媒体 manifest；
- 扫描并理解整条生产媒体；
- 生成 Job 内分类符号链接/索引视图；
- 切分候选片段并生成精确预览；
- 记录商品身份、动作、部位、景别、用途、质量、风险和采用状态；
- 生成下游语义检索索引、同语境替换池和素材缺口报告；
- 输出可供 Skill 2 直接消费的正式素材包。

## 专属代码

- `skills/tiktok-material-standardizer/code/materials.py`：素材扫描、准备、构建、检查和报告。
- `skills/tiktok-material-standardizer/code/README.md`：专属代码目录规则和兼容入口说明。

## 共用依赖

- `tiktok_remix/framework.py`：任务目录校验。
- `tiktok_remix/__main__.py`：统一 CLI 入口。
- `schemas/materials.schema.json`：素材清单格式约束。
- `schemas/product-intake.schema.json`、`schemas/product-facts-intake.schema.json`、`schemas/claim-policy.schema.json`：Gate 0 商品事实输入。
- `schemas/skill1-input.schema.json`、`schemas/skill1-handoff.schema.json`：Skill 1 输入绑定与正式交接清单。
- FFmpeg / FFprobe：读取媒体信息、切片和转码。

## 输入文件

- 已批准 Product Intake / Gate 0 事实快照；
- `inputs/skill1-input.json`：Product Intake、生产 manifest、参考 manifest 的版本和 SHA-256 绑定；
- `inputs/product_intake.json`、`inputs/product_facts.json`、`inputs/claim_policy.json`；
- 原始生产视频、图片、音频和剪辑辅助文件；
- 产品任务目录；
- `product.md` / `inputs/brief.json` 中的任务说明；新契约模式禁止在 `brief.json` 重复写入商品事实和声明授权；
- `inputs/manifest.json`；
- `materials/selection.json` 中的人工审核结果。

## 输出文件

- `materials/scan.json`
- `materials/analysis/candidate_NNN.jpg`
- `materials/selection.json`
- `materials/clips/<category>/clip_NNN.mp4`
- `materials/materials.json`
- `materials/material_report.md`

阶段 3 已实现：

- `artifacts/01_research/asset_classification.json`
- `artifacts/01_research/classified_library/`

阶段 4 已实现：

- `artifacts/01_research/shot_manifest.json`
- `artifacts/01_research/purpose_match_index.json`
- `artifacts/01_research/replacement_pools.json`
- `artifacts/01_research/material_coverage.json`
- `artifacts/01_research/material_gap_report.json`

阶段 5 已实现输出：

- `artifacts/01_research/selection.json`
- Gate 1-A / Gate 1-B 审核页面；
- Gate 1-B 批准后的正式 `materials.json` 和 Skill 1 交接包。

阶段 2 已实现输入契约加载、Schema 快照核验、逐文件 SHA-256 校验、Gate 0 审核页绑定、正式交接清单验证和 Research 指纹失效。阶段 3 已实现整条素材分类、缺少视觉证据时 fail-closed、多分类符号链接视图以及源文件大小/修改时间/SHA-256 复核。阶段 4 已实现显式微秒切分边界、首中尾帧与短预览、精确镜头事实、组合查询、跨来源优先替换池和覆盖/缺口报告。阶段 5 已实现 Gate 1-A / Gate 1-B 审核页、完整决策覆盖校验、人工修正、哈希失效、正式素材包封装和正式 Gate 1 前置校验；下游统一复用 `downstream_eligible()`，并要求 `selection_status=adopted`、`adopted=true`、`eligible_for_downstream=true` 三项同时成立。

## CLI 命令

```bash
python3 -m tiktok_remix validate <job-dir>
python3 -m tiktok_remix materials scan <job-dir> <source-dir>
python3 -m tiktok_remix materials prepare <job-dir>
python3 -m tiktok_remix materials build <job-dir>
python3 -m tiktok_remix materials check <job-dir>
python3 -m tiktok_remix materials review <job-dir>
python3 -m tiktok_remix materials approve <job-dir> --gate gate_1a --decisions <decisions.json> --comment reviewed
python3 -m tiktok_remix materials approve <job-dir> --gate gate_1b --decisions <decisions.json> --comment reviewed
python3 -m tiktok_remix materials package <job-dir>
```

## 测试文件

- `tests/test_materials.py`
- `tests/test_material_standardizer_v2.py`
- `tests/test_framework.py`

## 测试归属

Focused tests：

- `tests/test_materials.py`：素材扫描、双层分类、多分类符号链接视图、源媒体只读边界、精确微秒区间、镜头预览、组合检索、替换池、覆盖/缺口、候选选择、构建、检查、CLI 和迁移契约。

Supporting regression tests：

- `tests/test_scripts.py`：验证脚本阶段仍能读取素材分类和可用性。
- `tests/test_audio.py`：验证音频阶段仍可通过兼容入口复用 `require_binary` 和 `sha256_file`。
- `tests/test_framework.py`：验证任务目录框架和必需文件结构。

Project-level checks：

- `python3 -m unittest discover -s tests -p 'test_*.py'`

当前仓库未包含独立的 Node 工作台测试入口；后续真正新增该测试文件时再登记命令。

## 不负责的边界

- 不根据生产视频创建或扩展商品事实；
- 不生成脚本；
- 不生成口播、字幕或音乐；
- 不生成时间线或最终视频；
- 不替用户批准低质量、裁切风险或授权不明素材。
- 不移动、复制或改名原始生产媒体；分类大文件夹只允许使用 Job 内符号链接/索引视图。

## 兼容规则

当前运行事实源已迁移到 `skills/tiktok-material-standardizer/code/materials.py`。

旧入口 `tiktok_remix/materials.py` 保留为兼容层，只负责加载并转发 Skill 目录下的运行实现；`python3 -m tiktok_remix materials ...`、旧 Python import 和既有测试路径必须保持不变。
