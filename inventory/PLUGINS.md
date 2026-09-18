# 插件选装清单

快照：2026-09-18。这里分开记录 **15 个配置显式启用插件**、**10 个当前会话额外暴露能力的插件来源**和 **1 个仅发现缓存的来源**。同名 `sites` 的两个 Marketplace 条目分别记录，不能相加理解为 26 种互不重叠的功能。配置启用、Skill 可见、工具已暴露、服务授权与 Windows 可运行是五件不同的事。

本表来源：本机 `config.toml` 中仅提取插件 ID / enabled / Marketplace 类型；插件缓存中的版本目录；本次会话实际 Skill / 工具目录。未导出全量配置、认证状态、Cookie 或用户项目路径。版本是 Mac 快照；新机应通过官方入口取得兼容版本，不复制缓存目录。

## 安装入口与规则

- **P1：官方目录**。在 Windows Codex 的插件目录中按名称查找。应用自带或运行时管理的组件若已提供，无需再装；未显示时先检查当前 Windows 版本是否提供，不套用 Mac 缓存。Google Drive / Figma / GitHub 等服务按新机会话提示确认账户授权及目标资源权限。完成后新建会话，确认 Skill / 工具出现并执行下表的最小验收。
- **P2：Ponytail 仓库**。按下方命令添加公开 Marketplace 后安装。安装与 Hook 信任分开；审阅新机上实际 Hook 再授予需要的信任，不迁移 Mac 的信任记录。
- **P3：本仓自定义插件**。先读 [自定义资源说明](../custom/README.md)，然后从本仓 `custom` Marketplace 安装。源码、预设与依赖信息可复用；Python 环境、FFmpeg、路径和媒体流程在 Windows 重新验证。
- **P4：仅缓存**。没有安装建议；先确认实际需求和当前官方目录，再决定是否添加。

本机 CLI `codex plugin --help` 确认安装命令为 `plugin add`。新机先看同一命令的帮助；不要照搬旧资料里的 `plugin install`。所有命令应在已登录的新机执行。

```powershell
# P2：只在选中 Ponytail 时运行
codex plugin marketplace add https://github.com/DietrichGebert/ponytail.git
codex plugin add ponytail@ponytail

# P3：只在选中麟源混剪时，在本工具箱仓库根目录运行
codex plugin marketplace add ./custom
codex plugin add four-skill-video-workflow@linyuan-remix --json
```

官方 P1 的 Marketplace 路径由安装后的应用提供；本机记录的 `openai-bundled`、`openai-primary-runtime` 临时 / 运行时路径都不可移植。远程连接器可能随账号提供，但本表没有把登录同一账户视为新机授权和工具暴露已经验证。

## 配置显式启用：15 个

每项均在本机插件配置中 `enabled=true`。Windows 列表示迁移判断，**本次没有 Windows 实机验证**。


### documents@openai-primary-runtime

- 用途：创建、编辑和审阅 Word / DOCX 文档。
- 快照版本 / 来源：`26.909.61513`；应用运行时提供的官方本地 Marketplace。
- 会话证据：Skill 可见；文档控制工具已暴露。
- 选装入口：**P1**，按插件名称 `documents` 选择。
- Windows：使用 Windows 运行时依赖；不能复制 Mac 运行时目录。
- 授权：本地文档不需要第三方登录；远程文档按连接器授权。
- 验收：生成一页测试 DOCX，打开并检查版式。

### spreadsheets@openai-primary-runtime

- 用途：创建和检查 Excel 表格、公式与图表。
- 快照版本 / 来源：`26.909.61513`；应用运行时提供的官方本地 Marketplace。
- 会话证据：Spreadsheet / Excel Live Control Skill 可见。
- 选装入口：**P1**，按插件名称 `spreadsheets` 选择。
- Windows：文件工作流重新加载 Windows 依赖；桌面 Excel 控制需目标版本支持。
- 授权：本地 XLSX 无额外账户；实时 Excel 会话需用户授权。
- 验收：生成有简单公式的测试 XLSX，打开核对数值与公式。

### presentations@openai-primary-runtime

- 用途：创建或修改 PowerPoint / 演示文稿。
- 快照版本 / 来源：`26.909.61513`；应用运行时提供的官方本地 Marketplace。
- 会话证据：Skill 可见。
- 选装入口：**P1**，按插件名称 `presentations` 选择。
- Windows：字体和渲染工具在 Windows 单独确认。
- 授权：本地 PPTX 无额外账户；Google Slides 按连接器授权。
- 验收：生成 2 页测试 PPTX 并检查渲染。

### pdf@openai-primary-runtime

- 用途：读取、制作和检查 PDF。
- 快照版本 / 来源：`26.909.61513`；应用运行时提供的官方本地 Marketplace。
- 会话证据：Skill 可见；与独立 pdf Skill 重叠。
- 选装入口：**P1**，按插件名称 `pdf` 选择。
- Windows：Windows 渲染依赖和字体须验收。
- 授权：本地文件无额外账户。
- 验收：生成并渲染 1 页 PDF，检查中文字体。

### template-creator@openai-primary-runtime

- 用途：将常用文档成果做成个人模板 Skill。
- 快照版本 / 来源：`26.909.61513`；应用运行时提供的官方本地 Marketplace。
- 会话证据：Skill 可见。
- 选装入口：**P1**，按插件名称 `template-creator` 选择。
- Windows：模板内容可移植，引用路径需可配置。
- 授权：依实际产物格式和外部服务决定。
- 验收：在临时目录生成并检验一份简单模板。

### computer-use@openai-bundled

- 用途：本机桌面交互的历史组件。
- 快照版本 / 来源：`1.0.1001067`；应用内置官方 Marketplace。
- 会话证据：配置启用；本会话实际提供 unified-computer-use 工具。
- 选装入口：**P1**，按插件名称 `computer-use` 选择。
- Windows：Mac 本机组件不直接迁移；Windows 以官方当前可用入口为准。
- 授权：新机系统桌面 / 辅助功能权限按提示授予。
- 验收：确认 Windows 会话能读取所选测试应用；不可用则标记未支持。

### chrome@openai-bundled

- 用途：浏览器集成与用户 Chrome 会话。
- 快照版本 / 来源：`26.908.70816`；应用内置官方 Marketplace。
- 会话证据：配置启用；本会话由统一电脑操作工具提供相关入口。
- 选装入口：**P1**，按插件名称 `chrome` 选择。
- Windows：新机重装浏览器集成；不复制 Mac native-host 路径。
- 授权：需要浏览器连接和站点自己的登录态；不搬 Cookie。
- 验收：连接一个测试标签页并读取标题。

### record-and-replay@openai-bundled

- 用途：录制桌面步骤并转成可复用流程。
- 快照版本 / 来源：`1.0.1001067`；应用内置官方 Marketplace。
- 会话证据：Skill 可见；录制工具是否开放需任务时确认。
- 选装入口：**P1**，按插件名称 `record-and-replay` 选择。
- Windows：当前 Skill 描述针对 Mac；Windows 是否提供必须现场确认。
- 授权：录屏和桌面权限；仅用户明确要求时录制。
- 验收：确认官方 Windows 入口存在后录制无敏感内容的短流程。

### visualize@openai-bundled

- 用途：在对话中创建交互式可视化。
- 快照版本 / 来源：`1.0.37`；应用内置官方 Marketplace。
- 会话证据：Skill 可见。
- 选装入口：**P1**，按插件名称 `visualize` 选择。
- Windows：通过新机应用支持的可视化入口使用；不要迁移本机缓存。
- 授权：通常无第三方账户；外部数据源另授权。
- 验收：渲染一个简单交互图并检查操作。

### browser@openai-bundled

- 用途：Codex 应用内浏览器组件。
- 快照版本 / 来源：`26.908.70816`；应用内置官方 Marketplace。
- 会话证据：配置启用；当前统一电脑操作可提供浏览器表面。
- 选装入口：**P1**，按插件名称 `browser` 选择。
- Windows：由 Windows 应用当前版本提供，不能复制 Mac 包。
- 授权：站点登录按需进行。
- 验收：打开 example.com 并读取标题。

### ponytail@ponytail

- 用途：约束改动范围、减少不必要实现和审查复杂度。
- 快照版本 / 来源：`4.10.0`；https://github.com/DietrichGebert/ponytail.git。
- 会话证据：6 个顶层 Skill 可见；本会话 Full 模式已激活。
- 选装入口：**P2**，按插件名称 `ponytail` 选择。
- Windows：来自公开 Git Marketplace；Hook 的 Windows 执行链需现场验证。
- 授权：无第三方服务登录；Hook 需新机独立审阅和信任。
- 验收：新建会话确认 Ponytail Skill 和所选模式出现。

### four-skill-video-workflow@linyuan-remix

- 用途：商品视频脚本、音频、素材标准化和混剪流程。
- 快照版本 / 来源：`1.0.2`；本机原本地 Marketplace；本仓 custom/.agents/plugins/marketplace.json 提供重装入口。
- 会话证据：4 个 Skill 可见；本仓归档源码和预设。
- 选装入口：**P3**，按插件名称 `four-skill-video-workflow` 选择。
- Windows：上游说明：Windows ZIP / 插件结构兼容，完整媒体流程仍需实机验证。
- 授权：本地工具外，配音 / 模型等服务按选择重新配置；生产素材另行提供。
- 验收：先跑 verify --level smoke，再用少量无敏感素材完成 1 条视频；本仓省略的审核预览见 custom/README.md。

### codex-app-tools@openai-bundled

- 用途：管理 Codex 任务、项目、使用量与自动化。
- 快照版本 / 来源：`0.1.4`；应用内置官方 Marketplace。
- 会话证据：任务 / 项目 / 使用量等工具已暴露。
- 选装入口：**P1**，按插件名称 `codex-app-tools` 选择。
- Windows：使用 Windows 应用自带工具；个别 macOS 专属入口不能推定跨平台。
- 授权：同一 Codex 账户；本机项目路径和计划仍需分别配置。
- 验收：只读列出项目或查看使用量，不新建自动化做验收。

### sites@openai-bundled

- 用途：站点制作 / 托管的本机历史配置项。
- 快照版本 / 来源：`0.1.57`；应用内置官方 Marketplace。
- 会话证据：配置启用；当前会话实际 Skill 来自 curated-remote 0.1.65。
- 选装入口：**P1**，按插件名称 `sites` 选择。
- Windows：存在同名不同来源；新机优先当前官方目录版本，不并行复制两套。
- 授权：托管能力按新机账户确认；发布需具体任务授权。
- 验收：以当前官方版本生成本地测试预览；不以公开发布做默认验收。

### unified-computer-use@openai-bundled

- 用途：统一浏览器和本机应用交互。
- 快照版本 / 来源：`26.908.70816`；应用内置官方 Marketplace。
- 会话证据：cua 工具已暴露；可读取受支持表面的状态。
- 选装入口：**P1**，按插件名称 `unified-computer-use` 选择。
- Windows：本次工具源有 macOS 相关入口；Windows 支持范围需新机确认。
- 授权：系统桌面 / 浏览器连接权限及站点登录按需授权。
- 验收：读取启用的浏览器 / 应用表面，做一次无副作用操作。

## 当前会话额外暴露的来源：10 个

这些插件来源在本次会话可见 Skill 或工具，但没有包含在上面 15 个显式配置 ID 中。它们主要来自 `openai-curated-remote`；不要为了“和 Mac 一样”而自动把每项写入配置。P1 安装入口都以 Windows 官方插件目录实际结果为准。


### build-web-apps@openai-curated-remote

- 用途：构建和测试前端应用，含 React / shadcn / Stripe / Supabase 规范。
- 版本 / 来源：`0.1.2`，官方远程插件目录；本机缓存用于版本证据。
- 会话证据：6 个顶层 Skill 可见；未在本次盘点逐服务做授权健康检查。
- 选装入口：**P1**，在新机官方目录搜索 `build-web-apps`。
- Windows：Node.js 与项目依赖重新安装；具体项目组件不等于已安装服务；未实机验证。
- 授权：涉及 Stripe / Supabase 时在本机重新授权。
- 验收：启动一个本地测试项目并验收页面。

### build-web-data-visualization@openai-curated-remote

- 用途：选择并实现网页图表与数据可视化。
- 版本 / 来源：`0.1.21`，官方远程插件目录；本机缓存用于版本证据。
- 会话证据：顶层 data-visualization 路由 Skill 可见；未在本次盘点逐服务做授权健康检查。
- 选装入口：**P1**，在新机官方目录搜索 `build-web-data-visualization`。
- Windows：Node.js / 前端运行时按选用方案安装；未实机验证。
- 授权：数据源权限另行配置。
- 验收：用固定测试数据渲染一个图表。

### figma@openai-curated-remote

- 用途：Figma 文件、组件、FigJam、Slides、动画与设计转代码。
- 版本 / 来源：`11.0.0`，官方远程插件目录；本机缓存用于版本证据。
- 会话证据：Figma Skills 及读取 / 创建等工具已暴露；未在本次盘点逐服务做授权健康检查。
- 选装入口：**P1**，在新机官方目录搜索 `figma`。
- Windows：云端工具和本机资产桥接分别验证；不复制 Mac Bridge 路径；未实机验证。
- 授权：重新确认 Figma 账户及具体文件权限。
- 验收：读取一个已授权节点的元数据与截图。

### github@openai-curated-remote

- 用途：GitHub 仓库、PR、issue 和工作流读取 / 管理。
- 版本 / 来源：`0.1.12-5f7cd798dc99`，官方远程插件目录；本机缓存用于版本证据。
- 会话证据：GitHub connector 工具已暴露；无需独立 Skill 才能使用；未在本次盘点逐服务做授权健康检查。
- 选装入口：**P1**，在新机官方目录搜索 `github`。
- Windows：连接器与本机 gh CLI 是不同入口，分别验收；未实机验证。
- 授权：确认 GitHub 连接及仓库范围；gh 登录不等于连接器授权。
- 验收：只读获取一个可访问仓库或 PR。

### google-drive@openai-curated-remote

- 用途：Google Drive / Docs / Sheets / Slides 文档工作流。
- 版本 / 来源：`0.1.16`，官方远程插件目录；本机缓存用于版本证据。
- 会话证据：5 个 Skill 和相关连接器工具已暴露；未在本次盘点逐服务做授权健康检查。
- 选装入口：**P1**，在新机官方目录搜索 `google-drive`。
- Windows：云端文档入口随新机会话确认；桌面同步盘是另一组件；未实机验证。
- 授权：确认 Google 账户、文件权限和所需 scope。
- 验收：只读打开一个授权测试文档。

### hyperframes@openai-curated-remote

- 用途：HTML / GSAP 视频合成、组件与渲染。
- 版本 / 来源：`0.1.2`，官方远程插件目录；本机缓存用于版本证据。
- 会话证据：5 个 Skill 可见；未在本次盘点逐服务做授权健康检查。
- 选装入口：**P1**，在新机官方目录搜索 `hyperframes`。
- Windows：Node.js、渲染浏览器和视频依赖需 Windows 安装验收；未实机验证。
- 授权：外部素材或服务按任务授权。
- 验收：渲染一个很短的本地测试视频。

### investment-banking@openai-curated-remote

- 用途：投行与交易分析工作流、研究和材料制作。
- 版本 / 来源：`0.1.29`，官方远程插件目录；本机缓存用于版本证据。
- 会话证据：顶层路由 Skill 可见；未在本次盘点逐服务做授权健康检查。
- 选装入口：**P1**，在新机官方目录搜索 `investment-banking`。
- Windows：文档 / 表格运行时依赖按任务准备；未实机验证。
- 授权：需要的财务数据源单独授权；Skill 不提供数据订阅。
- 验收：用虚构数据生成一份简短分析草稿。

### plugin-management@openai-curated-remote

- 用途：发现插件、查看权限和依赖、管理连接。
- 版本 / 来源：`0.1.0`，官方远程插件目录；本机缓存用于版本证据。
- 会话证据：管理 Skill 及相关工具已暴露；未在本次盘点逐服务做授权健康检查。
- 选装入口：**P1**，在新机官方目录搜索 `plugin-management`。
- Windows：按 Windows 应用所暴露入口使用；未实机验证。
- 授权：每个连接器各自授权，不因管理插件存在而拥有权限。
- 验收：只读查看一个插件的依赖或权限。

### sites@openai-curated-remote

- 用途：制作、预览和托管网站。
- 版本 / 来源：`0.1.65`，官方远程插件目录；本机缓存用于版本证据。
- 会话证据：3 个 Skill 和 Sites 工具已暴露；未在本次盘点逐服务做授权健康检查。
- 选装入口：**P1**，在新机官方目录搜索 `sites`。
- Windows：这是当前会话版本；与 bundled 0.1.57 分开记录；未实机验证。
- 授权：确认托管账户；部署或发布由具体任务授权。
- 验收：创建本地 / 私有测试预览，不默认公开发布。

### superpowers@openai-curated-remote

- 用途：需求澄清、计划、测试、代码审查与并行执行流程。
- 版本 / 来源：`6.3.0`，官方远程插件目录；本机缓存用于版本证据。
- 会话证据：14 个工作流 Skill 可见；未在本次盘点逐服务做授权健康检查。
- 选装入口：**P1**，在新机官方目录搜索 `superpowers`。
- Windows：纯文本部分可迁移；Bash / Git 操作要适配 Windows shell；未实机验证。
- 授权：通常无需第三方服务；GitHub 等能力独立授权。
- 验收：新会话能选用一个适合当前任务的 Skill；不为验证而批量生成任务。

## 仅缓存，未据此认定安装或可用

| 来源 | 缓存版本 | 状态与操作 |
|---|---|---|
| `openai-templates@openai-curated-remote` | `0.1.1` | 本次 Skills / 工具目录未发现同名暴露证据，配置中也没有对应显式启用项。**P4**：只登记，不迁移缓存；需要模板时优先检查已经可见的 Template Creator。 |

## 新机如何减少重复安装

- 浏览器优先安装当前统一入口；旧 `browser`、`chrome`、`computer-use` 配置只作历史线索。
- Figma、PDF、Superpowers 的插件 Skill 与独立 Skill 有重叠，先选一个主要维护来源。
- `sites` 使用 Windows 当前官方目录的版本，不根据本机两个缓存目录装两遍。
- 不上传或复制 Marketplace 的 Mac 绝对路径、插件运行时、浏览器会话、Hook 信任文件或连接器授权数据。

来源与核验入口：[Ponytail 源仓库](https://github.com/DietrichGebert/ponytail)、[本仓自定义插件说明](../custom/README.md)、新机 `codex plugin --help` / `codex plugin marketplace --help`、Codex 应用实际插件目录。官方支持范围以新机当前界面与工具暴露为准。
