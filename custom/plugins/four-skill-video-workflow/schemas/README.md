# schemas 目录说明

这个目录存放项目的 **JSON Schema 数据契约**。

它不是具体执行代码，而是规定各阶段输入、输出、审批、证据、时间线等 JSON 文件应该长什么样。代码和测试会按这些规则校验数据：字段缺失、类型错误、状态不合法时，workflow 应该停止或报错。

简单理解：`schemas/` 是四个 Skill 工作流之间交换数据的“格式标准”和“验收规则”。

## 为什么不直接改中文文件名

这些 schema 文件名通常会被代码、测试、文档或历史产物引用。直接改名容易造成校验找不到文件，所以当前保持英文技术文件名，只在本说明里用中文解释含义。

## 文件分组

### 1. 工作流基础与状态

| 文件 | 作用 |
| --- | --- |
| `job.schema.json` | 定义一个 Job 任务的总体结构。 |
| `input-manifest.schema.json` | 定义正式输入素材清单。 |
| `reference-manifest.schema.json` | 定义参考素材、参考视频或参考资料清单。 |
| `artifact-base.schema.json` | 定义所有阶段产物共用的基础字段。 |
| `checkpoint.schema.json` | 定义 workflow 阶段检查点状态。 |
| `approval.schema.json` | 定义人工 Gate 审批记录。 |
| `error.schema.json` | 定义结构化错误信息。 |

### 2. 素材、产品事实、脚本与场景

| 文件 | 作用 |
| --- | --- |
| `preflight.schema.json` | 定义任务启动前的预检结果。 |
| `product-intake.schema.json` | 定义 Gate 0 已批准的商品输入、产品图和审核绑定。 |
| `product-facts-intake.schema.json` | 定义 Product Intake 生成的商品事实。 |
| `claim-policy.schema.json` | 定义允许、限制和禁止声明。 |
| `skill1-input.schema.json` | 将 Product Intake、生产清单和参考清单按版本及哈希绑定为 Skill 1 输入。 |
| `skill1-handoff.schema.json` | 定义 Skill 1 正式交接清单及逐文件 Schema/SHA-256 引用。 |
| `asset-classification.schema.json` | 定义整条生产素材的视觉分类、商品身份、主辅分类和继续切镜结论。 |
| `classified-library.schema.json` | 定义不复制原媒体的分类符号链接/索引视图。 |
| `shot-manifest.schema.json` | 定义精确镜头区间、逐镜头视觉事实、风险、质量、预览和待审核采用状态。 |
| `purpose-match-index.schema.json` | 定义支持必须、优先和排除条件的组合语义检索索引。 |
| `replacement-pools.schema.json` | 定义同语境镜头替换池及来源、人物、景别、角度和构图差异。 |
| `material-coverage.schema.json` | 定义标签候选、视觉合格、人物、来源和精确区间容量。 |
| `material-gap-report.schema.json` | 定义商品、质地、使用演示和 CTA 等关键素材缺口及复用风险。 |
| `selection-v3.schema.json` | 定义 Gate 1-B 人工采用结论和镜头下游资格。 |
| `skill1-subgate-approval.schema.json` | 定义 Gate 1-A / Gate 1-B 审核页、决策和产物哈希绑定。 |
| `product-facts-ref.schema.json` | 定义正式素材包对已批准商品事实的只读引用。 |
| `source-manifest-v3.schema.json` | 定义正式交接的生产源文件清单。 |
| `source-integrity.schema.json` | 定义源媒体大小、修改时间和 SHA-256 完整性证据。 |
| `product-facts.schema.json` | 定义产品事实、卖点、声明边界。 |
| `materials.schema.json` | 定义旧版素材分析结果。 |
| `materials-v2.schema.json` | 定义新版素材分析结果。 |
| `material-capability-summary.schema.json` | 定义 Skill 2 按角色和语义维度统计的精确镜头容量与复用压力。 |
| `structure-routes.schema.json` | 定义 8 条结构路线的全量评估、排除理由和 2–3 个可行候选。 |
| `proposal.schema.json` | 定义方案提议或候选方案结构。 |
| `script.schema.json` | 定义脚本文案结构。 |
| `scene-plan.schema.json` | 定义分镜、场景计划和槽位结构。 |
| `fact-ledger.schema.json` | 定义逐段口播的事实引用和授权类型。 |
| `script-violation-report.schema.json` | 定义脚本事实、主张、促销和素材容量检查结果。 |
| `variant-scene-plans.schema.json` | 定义全部视频的独立语义节拍、主镜头和备用镜头。 |
| `creative-intent.schema.json` | 定义镜头运动、字幕、贴纸、特效、SFX 和转场意图。 |
| `material-matching.schema.json` | 定义语义查询、精确区间、匹配理由和风险。 |
| `reuse-report.schema.json` | 定义精确区间、候选和来源复用统计。 |
| `skill1-feedback.schema.json` | 定义 Skill 2 发现的 Skill 1 分类冲突及下一 revision 建议。 |

### 3. 音频、字幕与音乐

| 文件 | 作用 |
| --- | --- |
| `audio-plan.schema.json` | 定义旁白、字幕、音乐等音频计划。 |
| `asset-manifest.schema.json` | 定义阶段产出的音频或其他资产清单。 |
| `timings.schema.json` | 定义旧版时间信息。 |
| `timings-v2.schema.json` | 定义新版微秒级时间信息。 |
| `music-plan.schema.json` | 定义音乐选择、授权和来源信息。 |
| `multi-voice-plan.schema.json` | 定义多音色音频批次的语言与候选身份。 |
| `voice-catalog.schema.json` | 定义带 SHA-256、字节数、上游标签和证据引用的客观音色目录。 |
| `candidate-voices.schema.json` | 定义可用或排除的音色候选结论。 |
| `batch-state.schema.json` | 定义多音色批次及各音色的执行状态。 |
| `technical-matrix.schema.json` | 定义多音色正式文件哈希、逐词对齐、响度、播放路径和失败候选的客观技术矩阵。 |
| `multi-voice-gate4-decision.schema.json` | 定义现有 Gate 4 听审结论，绑定原话、日期、目标数和每个正式 voice SHA。 |
| `audio-handoff.schema.json` | 定义批准后下游使用的多音色音频交接。 |

### 4. 混剪、时间线、包装与渲染

| 文件 | 作用 |
| --- | --- |
| `remix-batch.schema.json` | 定义批量混剪任务或批量变体结构。 |
| `timeline.schema.json` | 定义标准时间线结构。 |
| `edit-decisions.schema.json` | 定义剪辑决策，是混剪阶段的重要事实来源。 |
| `packaged-timeline.schema.json` | 定义包装后的时间线结构。 |
| `packaging-template.schema.json` | 定义包装模板结构。 |
| `packaging.schema.json` | 定义包装阶段输出结果。 |
| `visual-style.schema.json` | 定义视觉风格、字体、安全区等规则。 |
| `render-report.schema.json` | 定义渲染报告。 |
| `hyperframes-verification.schema.json` | 定义 HyperFrames 相关验证结果。 |

### 5. 编辑器交接与最终审核

| 文件 | 作用 |
| --- | --- |
| `capcut-handoff.schema.json` | 定义交给 CapCut/剪映的交接结构。 |
| `capcut-gui-evidence.schema.json` | 定义 GUI 操作证据和截图记录。 |
| `final-review.schema.json` | 定义最终审核结果。 |

## 和四个 Skill 的关系

四个 Skill 可以各自拥有实现代码，但它们之间交换的数据最好都符合这里的 schema：

1. Material Standardizer 产出素材、产品事实、输入清单相关 JSON。
2. Script Builder 产出脚本、方案、分镜相关 JSON。
3. Audio Builder 产出音频计划、字幕时间、音乐授权相关 JSON。
4. Smart Remixer 产出时间线、剪辑决策、包装、渲染和编辑器交接相关 JSON。

也就是说，Skill 负责“做事”，`schemas/` 负责规定“做出来的数据必须合格”。
