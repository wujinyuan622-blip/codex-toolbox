# Windows 工具箱全选清单

本清单对应 2026-11-21 的选择。145 项按需补装或复用，11 项检查 Windows 客户端是否已提供，4 项仅供参考。每条按「名称 + 类型」识别，同名的 CLI 与 Skill 各有一行。

## 在 Windows 上执行

1. 当用户选择本全选清单时，复用已有工具箱副本或克隆私有仓库。按 [仓库约定](AGENTS.md) 和 [Windows 指南](WINDOWS.md) 检查系统、架构、当前版本、已启用能力与第三方授权。
2. 先处理基础环境，再按依赖安装工具、Skills、插件和 MCP。来源与验收见 [CLI 明细](inventory/TOOLS.md)、[Skills 明细](inventory/skills.json)、[插件目录](inventory/PLUGINS.md)、[MCP 明细](inventory/MCP.md) 和 [自有资源说明](custom/README.md)。插件内的 Skills 随包一起恢复。同一能力由现有安装提供时，验证后记录对应来源。
3. 仅为安装做最小功能验证，例如读取测试页、解析样例文件或运行 agent-reach doctor。外部账号由用户在新机授权；需要登录、点击授权、重启或平台适配的项目先记录，继续完成其他项目。
4. 每完成一批，将名称、类型、实际来源、版本及结果写入工具箱本地 local/INSTALL-RESULT-YYYY-MM-DD.md。同日已有记录则追加，重开会话后按记录续办。报告逐条覆盖 145 项补装与 11 项内置检查；部分可用的条目标注具体可用范围。

## 网页、社媒与桌面操作

| 项目 | 类型 | 本次处理 | 用途与恢复要点 |
|---|---|---|---|
| `agent-reach` | 工具 | 补装或复用 | 选择网页或社媒数据渠道，检查哪些渠道能读取内容。 配合同名 Skill；各渠道的依赖和账号单独验证。 |
| `agent-browser` | 工具 | 补装或复用 | 让 Codex 打开网页、填表、截图、检查结果。 配合同名 Skill，需浏览器及兼容的 Node 环境。 |
| `OpenCLI（@jackwener/opencli）` | 工具 | 补装或复用 | 用已登录浏览器读取支持的网站。 依赖 Browser Bridge 扩展与站点登录。 |
| `Crawl4AI` | 工具 | 补装或复用 | 批量读取网页并提取结构化内容或 Markdown。 需要 Python 和浏览器。 |
| `Firecrawl CLI` | 工具 | 补装或复用 | 通过抓取服务提取网页内容。 服务权限和配额在新机核对。 |
| `agent-desktop` | 工具 | 补装或复用 | 读取 Windows 窗口、识别控件并操作桌面应用。 选核心 Skill 和 agent-desktop-windows，需桌面权限。 |
| `LinkSwift` | 工具 | 补装或复用 | 在支持的网盘页面获取文件下载链接。 浏览器用户脚本，需要脚本管理器和网盘登录。 |
| `agent-browser` | 独立 Skill | 补装或复用 | 浏览器导航、填表、截图与页面验收。 搭配同名 CLI 与浏览器。 |
| `mediacrawler` | 独立 Skill | 补装或复用 | 使用 MediaCrawler 获取公开平台内容。 需另装上游 MediaCrawler、Python 和浏览器，按平台重新登录。 |
| `playwright` | 独立 Skill | 补装或复用 | 用 Playwright 自动化浏览器流程。 CLI 可重新安装；.sh 包装器用 Git Bash / WSL 或改用原生命令 |
| `screenshot` | 独立 Skill | 补装或复用 | 截取桌面、窗口或局部画面。 本机包含 take_screenshot.ps1；需 Windows 桌面实测 |
| `agent-reach` | 独立 Skill | 补装或复用 | 选择并探活互联网搜索与平台读取后端。 工具箱可从上游恢复；各渠道的登录和可用性在新机单独验收。 |
| `agent-desktop` | 独立 Skill | 补装或复用 | 用系统辅助功能读取与操作桌面应用。 配合 Windows 平台指南与同名 CLI。 |
| `agent-desktop-windows` | 平台 Skill | 补装或复用 | 指导 agent-desktop 在 Windows 上读取和操作应用。 与核心 Skill 同版；可与 CLI 一起点选。 |
| `browser@openai-bundled` | 插件 | 核对内置 | 在 Codex 内打开、读取和操作网页。 客户端自带入口，在 Windows 会话核对。 |
| `chrome@openai-bundled` | 插件 | 核对内置 | 连接 Chrome 并操作允许访问的标签页。 客户端自带入口，在 Windows 会话核对。 |
| `unified-computer-use@openai-bundled` | 插件 | 核对内置 | 当前客户端可提供的桌面及浏览器操作。 客户端自带入口，在 Windows 会话核对。 |

## 飞书办公与协作

| 项目 | 类型 | 本次处理 | 用途与恢复要点 |
|---|---|---|---|
| `lark-cli（@larksuite/cli）` | 工具 | 补装或复用 | 让 Codex 从命令行操作飞书。 飞书各业务 Skill 的共用工具；按业务授权。 |
| `lark-approval` | 独立 Skill | 补装或复用 | 查询和处理本人飞书审批。 需飞书 CLI 与对应业务权限。 |
| `lark-apps` | 独立 Skill | 补装或复用 | 创建和托管妙搭应用。 需飞书 CLI 与对应业务权限。 |
| `lark-attendance` | 独立 Skill | 补装或复用 | 查询本人考勤记录。 需飞书 CLI 与对应业务权限。 |
| `lark-base` | 独立 Skill | 补装或复用 | 管理多维表格字段、记录、视图和流程。 需飞书 CLI 与对应业务权限。 |
| `lark-calendar` | 独立 Skill | 补装或复用 | 管理日程、忙闲与会议室。 需飞书 CLI 与对应业务权限。 |
| `lark-contact` | 独立 Skill | 补装或复用 | 按姓名或邮箱解析飞书通讯录成员。 需飞书 CLI 与对应业务权限。 |
| `lark-doc` | 独立 Skill | 补装或复用 | 读取和编辑飞书云文档。 需飞书 CLI 与对应业务权限。 |
| `lark-drive` | 独立 Skill | 补装或复用 | 管理飞书云盘文件和目录。 需飞书 CLI 与对应业务权限。 |
| `lark-event` | 独立 Skill | 补装或复用 | 监听和消费飞书实时事件。 需飞书 CLI 与对应业务权限。 |
| `lark-im` | 独立 Skill | 补装或复用 | 读取或按指令发送飞书消息并管理群聊。 需飞书 CLI 与对应业务权限。 |
| `lark-mail` | 独立 Skill | 补装或复用 | 查询、起草和按指令发送飞书邮件。 需飞书 CLI 与对应业务权限。 |
| `lark-markdown` | 独立 Skill | 补装或复用 | 管理飞书 Markdown 文件。 需飞书 CLI 与对应业务权限。 |
| `lark-minutes` | 独立 Skill | 补装或复用 | 检索与处理飞书妙记。 需飞书 CLI 与对应业务权限。 |
| `lark-note` | 独立 Skill | 补装或复用 | 按 ID 读取会议纪要详情。 需飞书 CLI 与对应业务权限。 |
| `lark-okr` | 独立 Skill | 补装或复用 | 管理目标、关键结果与进展。 需飞书 CLI 与对应业务权限。 |
| `lark-openapi-explorer` | 独立 Skill | 补装或复用 | 查找尚未封装的飞书原生 API。 需飞书 CLI 与对应业务权限。 |
| `lark-shared` | 独立 Skill | 补装或复用 | 配置飞书 CLI 与本机身份认证。 需飞书 CLI 与对应业务权限。 |
| `lark-sheets` | 独立 Skill | 补装或复用 | 读写飞书电子表格。 需飞书 CLI 与对应业务权限。 |
| `lark-skill-maker` | 独立 Skill | 补装或复用 | 将飞书 CLI 操作封装成自定义 Skill。 需飞书 CLI 与对应业务权限。 |
| `lark-slides` | 独立 Skill | 补装或复用 | 创建和编辑飞书幻灯片。 需飞书 CLI 与对应业务权限。 |
| `lark-task` | 独立 Skill | 补装或复用 | 管理飞书任务与任务清单。 需飞书 CLI 与对应业务权限。 |
| `lark-vc` | 独立 Skill | 补装或复用 | 查询已结束会议与会议纪要。 需飞书 CLI 与对应业务权限。 |
| `lark-vc-agent` | 独立 Skill | 补装或复用 | 控制会议机器人加入、离开与读取会中事件。 需飞书 CLI 与对应业务权限。 |
| `lark-whiteboard` | 独立 Skill | 补装或复用 | 读取和修改飞书画板。 需飞书 CLI 与对应业务权限。 |
| `lark-wiki` | 独立 Skill | 补装或复用 | 管理飞书知识库节点和权限。 需飞书 CLI 与对应业务权限。 |
| `lark-workflow-meeting-summary` | 独立 Skill | 补装或复用 | 汇总一段时间的会议纪要。 需飞书 CLI 与对应业务权限。 |
| `lark-workflow-standup-report` | 独立 Skill | 补装或复用 | 汇总日程与未完成任务。 需飞书 CLI 与对应业务权限。 |

## 文档、表格与知识库

| 项目 | 类型 | 本次处理 | 用途与恢复要点 |
|---|---|---|---|
| `humanizer` | 独立 Skill | 补装或复用 | 改写文案，减少模板化与机械表达 |
| `linear` | 独立 Skill | 补装或复用 | 管理 Linear 事项与项目。 需要 Linear 连接。 |
| `notion-research-documentation` | 独立 Skill | 补装或复用 | 检索 Notion 内容并生成带来源文档。 需要 Notion 授权。 |
| `pdf` | 独立 Skill | 补装或复用 | 读取、生成并检查 PDF 版式。 独立 Skill；也可在文档插件内选择 PDF 能力。 |
| `document-skills@anthropic-agent-skills` | 插件 | 补装或复用 | Anthropic 的 Word、Excel、PPT、PDF Skills |
| `documents@openai-primary-runtime` | 插件 | 补装或复用 | 起草和修订 Word 文档，检查排版。 以新机的插件目录和运行时为准。 |
| `pdf@openai-primary-runtime` | 插件 | 补装或复用 | PDF 读写与版面检查。 以新机的插件目录和运行时为准。 |
| `presentations@openai-primary-runtime` | 插件 | 补装或复用 | 创建、修改并检查幻灯片。 以新机的插件目录和运行时为准。 |
| `spreadsheets@openai-primary-runtime` | 插件 | 补装或复用 | 制作和分析 Excel 工作簿；已连接的 Excel 会话可操作打开的文件。 以新机的插件目录和运行时为准。 |
| `template-creator@openai-primary-runtime` | 插件 | 补装或复用 | 把可复用的成品样式和结构制成模板。 以新机的插件目录和运行时为准。 |
| `google-drive@openai-curated-remote` | 插件 | 补装或复用 | Drive、Docs、Sheets 和 Slides。 按新机账号和插件目录提供情况选用。 需对应服务授权。 工具箱记录 0.1.27；下方功能名按本机 0.1.28 包复核。 |
| `pages@openai-curated-remote` | 插件 | 补装或复用 | 创建、更新并整理 ChatGPT 空间里的页面。 按新机账号和插件目录提供情况选用。 |

## 电商、广告与市场研究

| 项目 | 类型 | 本次处理 | 用途与恢复要点 |
|---|---|---|---|
| `cross-border-ecommerce` | 独立 Skill | 补装或复用 | 评估跨境电商市场、履约与进入策略 |
| `seo-audit` | 独立 Skill | 补装或复用 | 审查网站技术与内容 SEO |
| `ad-creative` | 独立 Skill | 补装或复用 | 生成和迭代广告创意文案 |
| `influencer-marketing` | 独立 Skill | 补装或复用 | 设计达人合作与效果评估流程 |
| `ads` | 独立 Skill | 补装或复用 | 广告分析入口、核心校验和共用政策。 其余 ads-* 使用本核心的公共文件。 |
| `ads-amazon` | 独立 Skill | 补装或复用 | Amazon 广告只读审计 |
| `ads-report` | 独立 Skill | 补装或复用 | 生成广告分析报告 |
| `ads-validate` | 独立 Skill | 补装或复用 | 检查广告数据与分析结果的格式 |
| `shopify@openai-curated-remote` | 插件 | 补装或复用 | Shopify 店铺或应用开发。 按新机账号和插件目录提供情况选用。 需对应服务授权。 |

## 视频、图片与音频

| 项目 | 类型 | 本次处理 | 用途与恢复要点 |
|---|---|---|---|
| `FFmpeg` | 工具 | 补装或复用 | 剪切、转码、合并和混合视频或音频。 |
| `ffprobe` | 工具 | 补装或复用 | 读取媒体的时长、编码、分辨率和音轨。 与 FFmpeg 同套发行。 |
| `yt-dlp` | 工具 | 补装或复用 | 下载有权获取的视频或音频，并列出可用格式。 合并音视频通常需要 FFmpeg。 |
| `imagegen` | 系统 Skill | 核对内置 | 生成或编辑图片、插画和产品视觉素材 |
| `batch-video-remix` | 独立 Skill | 补装或复用 | 按音轨与开头素材批量生成竖屏商品视频。 Python / FFmpeg 可移植；生成的 shell 启动片段需在 Windows 调整 |
| `remotion-video` | 独立 Skill | 补装或复用 | 用 React / Remotion 编程制作视频 |
| `speech` | 独立 Skill | 补装或复用 | 调用 OpenAI 语音 API 生成配音。 Python 工作流可迁移；需重新配置 API 授权 |
| `transcribe` | 独立 Skill | 补装或复用 | 音视频转写与说话人区分。 Python 工作流可迁移；需重新配置 API 授权 |
| `remotion-best-practices` | 独立 Skill | 补装或复用 | 按任务路由 Remotion 视频实现规范 |
| `four-skill-video-workflow@linyuan-remix` | 插件 | 补装或复用 | 把商品素材标准化，编写脚本、制作音轨并混剪出片。 Windows 视频全流程待实测；Mac 剪映交接及 MLX 配音需另行适配。 |
| `hyperframes@openai-curated-remote` | 插件 | 补装或复用 | 视频合成与动画。 按新机账号和插件目录提供情况选用。 |

## 网站、设计与可视化

| 项目 | 类型 | 本次处理 | 用途与恢复要点 |
|---|---|---|---|
| `figma-implement-design` | 独立 Skill | 补装或复用 | 将 Figma 设计实现为前端代码。 需要设计文件的 Figma 权限。 |
| `figma-use` | 独立 Skill | 补装或复用 | 通过 Figma 工具读取或修改设计文件。 需要可用的 Figma 连接。 |
| `frontend-design` | 独立 Skill | 补装或复用 | 设计并实现有明确视觉风格的页面 |
| `ui-ux-pro-max` | 独立 Skill | 补装或复用 | 检索界面设计规范与设计方案 |
| `web-design-guidelines` | 独立 Skill | 补装或复用 | 审查网页交互与可访问性规范 |
| `example-skills@anthropic-agent-skills` | 插件 | 补装或复用 | 视觉/前端设计、协作文档、Web 测试、MCP 与 Skill 开发 |
| `visualize@openai-bundled` | 插件 | 核对内置 | 直接在对话中呈现图表或交互式可视化。 客户端自带入口，在 Windows 会话核对。 与另一来源同名，选择实际可用的一个。 |
| `build-web-apps@openai-curated-remote` | 插件 | 补装或复用 | 前端应用开发与测试。 按新机账号和插件目录提供情况选用。 |
| `build-web-data-visualization@openai-curated-remote` | 插件 | 补装或复用 | 网页数据可视化。 按新机账号和插件目录提供情况选用。 |
| `figma@openai-curated-remote` | 插件 | 补装或复用 | Figma 设计操作。 按新机账号和插件目录提供情况选用。 需对应服务授权。 |
| `sites@openai-curated-remote` | 插件 | 补装或复用 | 站点构建和托管。 按新机账号和插件目录提供情况选用。 |
| `visualize@openai-curated-remote` | 插件 | 补装或复用 | 直接在对话中呈现图表或交互式可视化。 按新机账号和插件目录提供情况选用。 与另一来源同名，选择实际可用的一个。 |

## 开发、测试与部署

| 项目 | 类型 | 本次处理 | 用途与恢复要点 |
|---|---|---|---|
| `CodeGraph（@colbymchenry/codegraph）` | 工具 | 补装或复用 | 给项目建索引，查询代码符号、引用和调用关系。 可接 codegraph MCP。 |
| `OpenSpec（@fission-ai/openspec）` | 工具 | 补装或复用 | 用规格、提案和任务清单组织软件变更。 |
| `Vercel CLI（vercel）` | 工具 | 补装或复用 | 从终端管理 Vercel 项目和部署。 需登录 Vercel。 |
| `review-agent` | 系统 Skill | 核对内置 | 只读代码缺陷审查 |
| `cloudflare-deploy` | 独立 Skill | 补装或复用 | 部署 Cloudflare Workers / Pages 项目 |
| `deploy-proxy-network` | 独立 Skill | 补装或复用 | 规划和交付电商代理网络。 客户端可迁移；服务器脚本仍在目标 Linux 执行 |
| `gh-address-comments` | 独立 Skill | 补装或复用 | 读取并处理 GitHub PR 审查意见。 需 GitHub 授权。 |
| `gh-fix-ci` | 独立 Skill | 补装或复用 | 定位 GitHub Actions 检查失败。 需 GitHub 授权。 |
| `karpathy-guidelines` | 独立 Skill | 补装或复用 | 控制代码改动范围并落实验证 |
| `netlify-deploy` | 独立 Skill | 补装或复用 | 部署和检查 Netlify 网站 |
| `security-best-practices` | 独立 Skill | 补装或复用 | 检查 Python / JS / TS / Go 安全实践 |
| `security-threat-model` | 独立 Skill | 补装或复用 | 梳理代码库资产、信任边界与威胁 |
| `sentry` | 独立 Skill | 补装或复用 | 只读查询 Sentry 错误与事件。 需要 Sentry 只读权限。 |
| `vercel-deploy` | 独立 Skill | 补装或复用 | 创建 Vercel 网站部署。 优先 Windows CLI；备用 .sh 脚本需 Git Bash / WSL |
| `yeet` | 独立 Skill | 补装或复用 | 按用户指令提交、推送并创建 GitHub PR。 需 GitHub 授权。 |
| `codebase-design` | 独立 Skill | 补装或复用 | 分析模块边界和代码架构 |
| `domain-modeling` | 独立 Skill | 补装或复用 | 梳理业务概念和领域模型 |
| `improve-codebase-architecture` | 独立 Skill | 补装或复用 | 评估并改进代码库架构 |
| `python-resilience` | 独立 Skill | 补装或复用 | 为 Python 外部调用加入合理重试与容错 |
| `python-testing-patterns` | 独立 Skill | 补装或复用 | 设计 Python 测试与必要测试数据 |
| `systematic-debugging` | 独立 Skill | 补装或复用 | 追踪根因并验证修复。 核心文本可迁移；附带 .sh 辅助脚本需 Git Bash / WSL |
| `claude-api@anthropic-agent-skills` | 插件 | 补装或复用 | Claude API 开发参考 |
| `context7@context7-marketplace` | 插件 | 补装或复用 | 库与框架文档查询。 已用插件时先核对附带的 MCP。 |
| `ponytail@ponytail` | 插件 | 补装或复用 | 简化开发与审查 |
| `github@openai-curated-remote` | 插件 | 补装或复用 | 在 Codex 内连接 GitHub，处理仓库、Issue 和 PR。 按新机账号和插件目录提供情况选用。 需对应服务授权。 |
| `superpowers@openai-curated-remote` | 插件 | 补装或复用 | 开发与验证工作流。 按新机账号和插件目录提供情况选用。 |

## 财务、投行与回测

| 项目 | 类型 | 本次处理 | 用途与恢复要点 |
|---|---|---|---|
| `jupyter-notebook` | 独立 Skill | 补装或复用 | 创建和维护 Jupyter 笔记本。 需要 Python 和对应的 notebook 环境。 |
| `backtesting-frameworks` | 独立 Skill | 补装或复用 | 设计避免前视偏差的交易回测。 用于设计回测及检查前视偏差。 |
| `investment-banking@openai-curated-remote` | 插件 | 补装或复用 | 制作估值模型、交易材料和投行分析。 按新机账号和插件目录提供情况选用。 |

## 麟源内部工作台

| 项目 | 类型 | 本次处理 | 用途与恢复要点 |
|---|---|---|---|
| `linyuan-certificate-authenticator` | 独立 Skill | 补装或复用 | 内网工作台员工 HTTPS 首次接入指南。 需要私有源仓库权限及目标工作台的证书资料。 |
| `linyuan-feishu-approval` | 独立 Skill | 补装或复用 | 将员工注册审核、自助改密与通知流程接入项目。 需要私有源仓库权限、飞书应用与项目配置。 |
| `linyuan-release-check` | 独立 Skill | 补装或复用 | 验证公司工具改动的测试、发布和交付结果 |

## 基础环境、Git 与工具管理

| 项目 | 类型 | 本次处理 | 用途与恢复要点 |
|---|---|---|---|
| `Codex App` | 工具 | 补装或复用 | 在 Windows 桌面打开项目，使用 Codex。 使用已有客户端，核对账号。 |
| `Codex CLI` | 工具 | 补装或复用 | 在终端运行 Codex 任务。 桌面版使用者按需选。 |
| `Git` | 工具 | 补装或复用 | 克隆项目、记录版本、同步工具箱。 |
| `GitHub CLI（gh）` | 工具 | 补装或复用 | 在终端登录 GitHub、访问私库、管理 PR。 私库需要 GitHub 授权。 |
| `Node.js` | 工具 | 补装或复用 | 为浏览器、飞书等 JavaScript 工具提供运行环境。 按所选工具核对兼容版本。 |
| `npm` | 工具 | 补装或复用 | 安装和更新 Node.js 工具。 一般随 Node.js 提供。 |
| `Python` | 工具 | 补装或复用 | 运行调研、办公或媒体处理脚本。 工具箱的多项配方采用 3.12。 |
| `uv` | 工具 | 补装或复用 | 安装指定 Python 版本、建立独立环境、管理 Python 工具。 |
| `mise` | 工具 | 补装或复用 | 为不同项目管理多套开发工具版本。 按项目需求选，核对 Windows 后端。 |
| `Corepack（corepack）` | 工具 | 补装或复用 | 为项目匹配所需的 pnpm 或 Yarn 等包管理器。 |
| `undici` | 工具 | 补装或复用 | 给 Node.js 程序提供 HTTP 客户端。 项目依赖，通常由项目安装。 |
| `Claude Code（@anthropic-ai/claude-code）` | 工具 | 补装或复用 | 在终端用 Claude 辅助编程。 需要自己的服务授权。 |
| `Gemini CLI（@google/gemini-cli）` | 工具 | 补装或复用 | 在终端用 Gemini 阅读代码和处理任务。 需要自己的服务授权。 |
| `openai-docs` | 系统 Skill | 核对内置 | 核对 Codex / OpenAI 产品与 API 官方资料。 优先核对系统版；独立版同名且内容有差异。 |
| `skill-creator` | 系统 Skill | 核对内置 | 创建或维护 Skill |
| `skill-installer` | 系统 Skill | 核对内置 | 从可信 GitHub 仓库按需安装 Skill |
| `define-goal` | 独立 Skill | 补装或复用 | 把任务整理成明确目标和验收条件 |
| `find-skills` | 独立 Skill | 补装或复用 | 搜索和挑选适用的 Skill |
| `openai-docs` | 独立 Skill | 补装或复用 | 核对 Codex / OpenAI 产品与 API 官方资料。 优先核对系统版；独立版同名且内容有差异。 |
| `grilling` | 独立 Skill | 补装或复用 | 逐层检验计划与关键假设 |
| `academy-guide@anthropic-agent-skills` | 插件 | 补装或复用 | 按问题推荐 Claude Academy 的课程、教程和使用示例。 |
| `codex-app-tools@openai-bundled` | 插件 | 核对内置 | 任务、项目与自动化。 客户端自带入口，在 Windows 会话核对。 |
| `discernment-nudge@anthropic-agent-skills` | 插件 | 补装或复用 | 为结论或草稿提示需要复核的依据与假设。 |
| `plugin-management@openai-curated-remote` | 插件 | 补装或复用 | 插件管理。 按新机账号和插件目录提供情况选用。 |
| `work-pets@openai-curated-remote` | 插件 | 补装或复用 | 创建和管理 Codex 或 ChatGPT 中的虚拟伙伴。 按新机账号和插件目录提供情况选用。 |

## MCP 服务与连接

| 项目 | 类型 | 本次处理 | 用途与恢复要点 |
|---|---|---|---|
| `mcporter` | 工具 | 补装或复用 | 从命令行发现、检查和调用 MCP 服务。 仅给选中的服务配置授权。 |
| `openaiDeveloperDocs` | MCP | 补装或复用 | 让 Codex 搜索和读取 OpenAI 官方开发文档。 远程公共服务。 |
| `exa` | MCP | 补装或复用 | 从 Codex 或 mcporter 发起网页搜索。 需要配置服务，工具箱仅记录连接信息。 |
| `codegraph` | MCP | 补装或复用 | 让 Codex 直接调用 CodeGraph 的项目索引。 需要 CodeGraph CLI，并对目标项目建索引。 |
| `@playwright/mcp` | MCP | 补装或复用 | 通过 MCP 操作浏览器、执行网页步骤。 需安装浏览器。 |
| `@upstash/context7-mcp` | MCP | 补装或复用 | 通过 MCP 查询库或框架的版本化文档。 已选 Context7 插件时先核对插件提供的连接。 |
| `@modelcontextprotocol/server-filesystem` | MCP | 补装或复用 | 让 Codex 访问指定的本地目录。 需指定可访问的目录。 |
| `@modelcontextprotocol/server-memory` | MCP | 补装或复用 | 读写用于持久记忆的知识图谱。 独立存储，按需配置。 |
| `GitHub MCP` | MCP | 补装或复用 | 让 Codex 通过服务查询仓库、Issue 和 PR。 库内登记旧包 @modelcontextprotocol/server-github；Windows 选择当前 GitHub 官方服务并核对权限。 |
| `node_repl` | MCP | 核对内置 | 提供交互式 JavaScript 运行环境。 由新机客户端提供，先检查实际入口。 |

## 仅供辨认的旧入口和 Mac 专项

| 项目 | 类型 | 本次处理 | 用途与恢复要点 |
|---|---|---|---|
| `agent-desktop-macos` | 独立 Skill | 仅供参考 | macOS 桌面自动化平台指南。 Windows 使用同版 skills/agent-desktop-windows，跳过本条 Mac 专项 |
| `computer-use（旧 MCP）` | MCP | 仅供参考 | 历史桌面操作服务。 原机配置已禁用，见桌面操作或 unified-computer-use。 |
| `computer-use@openai-bundled` | 插件 | 仅供参考 | 历史桌面操作入口。 历史入口，核对新机的 unified-computer-use。 |
| `record-and-replay@openai-bundled` | 插件 | 仅供参考 | 录制桌面操作并复用；现有 Skill 针对 Mac。 归档里的操作说明针对 Mac，Windows 尚无已核实的对应实现。 |
