# 插件选装清单

2026-11-20，Mac 配置显式启用 20 项。另列本次会话能看到的官方目录能力。版本来自本机包目录，实际授权和 Windows 支持在目标设备核验。

## 20 个显式启用项

| 插件 ID | 本机版本线索 | 用途 | Windows 恢复 |
|---|---|---|---|
| `academy-guide@anthropic-agent-skills` | local | 学习指导 | 按下方市场来源选装；新任务验证工具/Skill |
| `browser@openai-bundled` | 26.1111.71025 | 内置浏览器 | 先检查客户端自带功能及系统权限，无法发现时标记平台待核对 |
| `chrome@openai-bundled` | 26.1111.71025 | Chrome 集成 | 先检查客户端自带功能及系统权限，无法发现时标记平台待核对 |
| `claude-api@anthropic-agent-skills` | local | Claude API 开发参考 | 按下方市场来源选装；新任务验证工具/Skill |
| `codex-app-tools@openai-bundled` | 26.1111.71025 | 任务、项目与自动化 | 先检查客户端自带功能及系统权限，无法发现时标记平台待核对 |
| `computer-use@openai-bundled` | 1.0.1001895 | 历史桌面操作入口 | 先检查客户端自带功能及系统权限，无法发现时标记平台待核对 |
| `context7@context7-marketplace` | 1.0.2 | 库与框架文档查询 | 按下方市场来源选装；新任务验证工具/Skill |
| `discernment-nudge@anthropic-agent-skills` | local | 结果复核指导 | 按下方市场来源选装；新任务验证工具/Skill |
| `document-skills@anthropic-agent-skills` | local | Anthropic 的 Word、Excel、PPT、PDF Skills | 按下方市场来源选装；新任务验证工具/Skill |
| `documents@openai-primary-runtime` | 26.1118.11504 | Word 文档 | 在插件目录检查 Installed，按需启用并测试 |
| `example-skills@anthropic-agent-skills` | local | 视觉/前端设计、协作文档、Web 测试、MCP 与 Skill 开发 | 按下方市场来源选装；新任务验证工具/Skill |
| `four-skill-video-workflow@linyuan-remix` | 1.0.2 | 四阶段视频工作流 | 按[本仓安装说明](../custom/README.md)选装并跑 smoke；Windows 完整渲染待验 |
| `pdf@openai-primary-runtime` | 26.1118.11504 | PDF 读写与版面检查 | 在插件目录检查 Installed，按需启用并测试 |
| `ponytail@ponytail` | 5.3.3 | 简化开发与审查 | 按下方市场来源选装；新任务验证工具/Skill |
| `presentations@openai-primary-runtime` | 26.1118.11504 | 演示文稿 | 在插件目录检查 Installed，按需启用并测试 |
| `record-and-replay@openai-bundled` | 1.0.1001895 | 录制桌面操作并复用；现有 Skill 针对 Mac | 先检查客户端自带功能及系统权限，无法发现时标记平台待核对 |
| `spreadsheets@openai-primary-runtime` | 26.1118.11504 | 电子表格和 Excel | 在插件目录检查 Installed，按需启用并测试 |
| `template-creator@openai-primary-runtime` | 26.1118.11504 | 成果模板 | 在插件目录检查 Installed，按需启用并测试 |
| `unified-computer-use@openai-bundled` | 26.1111.71025 | 当前客户端可提供的桌面及浏览器操作 | 先检查客户端自带功能及系统权限，无法发现时标记平台待核对 |
| `visualize@openai-bundled` | 1.0.97 | 对话内可视化 | 先检查客户端自带功能及系统权限，无法发现时标记平台待核对 |

## 按来源安装

先检查桌面版的 Plugins → Installed。需要第三方来源时，在有 CLI 的终端运行 `codex plugin marketplace list`。仅添加缺少的市场，再用 `codex plugin add 插件名@市场名` 安装表中的具体 ID。CLI 语法以目标机的 `codex plugin --help` 为准。

- Anthropic 来源为 [anthropics/skills](https://github.com/anthropics/skills)。选文档包时，添加来源的命令是 `codex plugin marketplace add https://github.com/anthropics/skills.git --ref 1780c5e5a552fd4d1c9d6a7b0cab26b0c2bef064`，随后运行 `codex plugin add document-skills@anthropic-agent-skills`。新任务用一个小样本验证需要的文档格式。
- Context7 来源为 [upstash/context7](https://github.com/upstash/context7)。添加该 GitHub 市场后安装上表的 Context7 插件，做一次只读文档查询。
- Ponytail 来源为 [DietrichGebert/ponytail](https://github.com/DietrichGebert/ponytail)。检查新机上的 Hook 并按需信任。
- 私人混剪插件的市场根位于本仓 `custom`。在仓库根执行 `codex plugin marketplace add ./custom` 后，安装表中的私人插件。

## 本次会话另外可用的目录来源

这些条目通过会话提供的 Skills 或连接器识别。Windows 上从官方插件目录按需选择。涉及外部服务时，在新机做一次授权范围内的只读验证。

| 目录来源 | 本机缓存版 | 用途 |
|---|---|---|
| `build-web-apps@openai-curated-remote` | 0.1.2 | 前端应用开发与测试 |
| `build-web-data-visualization@openai-curated-remote` | 0.1.21 | 网页数据可视化 |
| `figma@openai-curated-remote` | 20.0.0 | Figma 设计操作 |
| `github@openai-curated-remote` | 0.1.13-77c10e110b37 | GitHub 仓库连接 |
| `google-drive@openai-curated-remote` | 0.1.27 | Drive、Docs、Sheets 和 Slides |
| `hyperframes@openai-curated-remote` | 0.1.2 | 视频合成与动画 |
| `investment-banking@openai-curated-remote` | 0.1.29 | 投行分析工作流 |
| `pages@openai-curated-remote` | 0.1.26 | 维护 ChatGPT 页面和空间 |
| `plugin-management@openai-curated-remote` | 0.1.0 | 插件管理 |
| `shopify@openai-curated-remote` | 4.1.4 | Shopify 店铺或应用开发 |
| `sites@openai-curated-remote` | 1.1.7 | 站点构建和托管 |
| `superpowers@openai-curated-remote` | 7.0.1 | 开发与验证工作流 |
| `visualize@openai-curated-remote` | 1.0.109 | 对话内可视化 |
| `work-pets@openai-curated-remote` | 0.1.6 | 管理桌面伙伴 |

本次会话的 Visualize Skill 来自远程目录，表内也记录了同名 bundled 配置。Sites 已从显式启用表移出，本次会话仍提供该能力。openai-templates 仅见缓存，本次未选为迁移项。

原已登记插件的逐项样例验收仍可查阅[9 月明细](https://github.com/wujinyuan622-blip/codex-toolbox/blob/af6714d24dab70268c4482635f991e8510d0e40b/inventory/PLUGINS.md)。安装版本与本机启用状态以本页为准。
