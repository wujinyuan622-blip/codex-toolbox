# CLI、运行环境与安装明细

快照：2026-11-20，macOS ARM64。下表版本通过本机命令或包元数据读取；这些命令**没有在 Windows 上实测**。安装前检查已有项，只安装选中的工具，逐条运行并在非零退出时停止该项。不要把整页作为批处理运行。

版本列用于识别当前配置，不强制新机锁到旧版本。表中未指定版本的安装命令获取上游当前版本，安装后记录实际版本。Node 工具按当前 `engines` 再核验；本机 agent-browser 和 mcporter 均要求 Node 24+。

## 基础环境

| 工具 / 本机版本 | 用途与选择 | Windows 安装来源或命令 | 依赖 / 登录 | 验收 |
|---|---|---|---|---|
| Codex App / CLI 0.147.0 | 必选 App；CLI 按需要 | [Windows 官方页](https://learn.chatgpt.com/docs/windows/windows-app)，按当前页面安装原生 App；CLI 按官方当前说明，不拷贝 Mac binary | 同一 ChatGPT 账号正常登录 | 新任务能执行本地命令；CLI 可用时 `codex --version` |
| Git / 2.50.1 Apple Git | 克隆和更新工具箱 | `winget install --id Git.Git -e --source winget`；[官方 Windows 下载](https://git-scm.com/install/windows) | 首次提交时配置自己的姓名/邮箱，不复制原机身份 | `git --version` |
| GitHub CLI / 2.95.0 | 访问私有仓库 | 从 [GitHub CLI 官方安装页](https://github.com/cli/cli#installation) 的 Windows 链接安装 | `gh auth login` | `gh auth status`；`gh repo view wujinyuan622-blip/codex-toolbox --json name,isPrivate` |
| Node.js / 24.18.0 | npm 工具依赖 | [Node 官方下载](https://nodejs.org/en/download)，选择兼容的 24+ 稳定/LTS版本和本机架构 | npm 随 Node 安装；不复制 Mac 的 NVM 目录 | `node --version`；`npm --version` |
| npm / 11.16.0 | Node 包管理 | 随 Node 提供；不另装旧版以追齐快照 | Node | `npm --version` |
| Python / 3.12.13 | 脚本、Agent Reach、视频工具 | 可从 [Python 官方](https://www.python.org/downloads/windows/) 安装 3.12；也可选下行 uv 管理的 `uv python install 3.12` | 两种方式选一套清楚的解释器；uv 管理的 Python 不保证注册 `py` 启动器 | `py -3.12 --version` 或 `uv run --python 3.12 python --version`，记录实际入口 |
| uv / 0.11.26 | 隔离安装 Python 工具 | `winget install --id=astral-sh.uv -e`；[官方安装](https://docs.astral.sh/uv/getting-started/installation/) | 可先于 Python 安装 | `uv --version` |
| mise / 2026.7.0 | 原 Mac 的运行时管理器，可选 | [mise 官方](https://mise.jdx.dev/)；新机已用 Node+uv 时无需为复刻 Mac 再装一套 | 不复制 Mac installs/shims；Windows支持和所选后端按官网核对 | 如选用，`mise --version` 并确认实际工具路径 |

安装运行时后重开终端，让 PATH 生效。若 PowerShell 调用 `npm.ps1` 受执行策略阻止，可使用对应 `npm.cmd` / `npx.cmd`；不需要把系统执行策略改成无限制。Windows x64 与 ARM64 包按真实架构选。

## 网页与调研

| 工具 / 本机版本 | 用途 | Windows 安装方法 | 依赖 / 授权 | 最小验收 |
|---|---|---|---|---|
| agent-browser / 0.34.0 | 网页交互、截图、浏览器验收，日常优先 | `npm install -g agent-browser`，再 `agent-browser install`；[官方步骤](https://agent-browser.dev/installation) | Node 24+；下载浏览器；普通网页无账号 | `agent-browser doctor`，独立会话打开 example.com、取标题、关闭 |
| Agent Reach / 1.5.0 | 外部平台能力路由与健康检查 | [上游安装指南](https://github.com/Panniantong/Agent-Reach/blob/main/docs/install.md)；下方给隔离环境配方 | Python，所选渠道需要的 gh/Node/浏览器等；平台授权分别做 | `agent-reach doctor`，只要求选中渠道通过 |
| OpenCLI / 1.8.6 | 复用已登录浏览器读取社媒 | 原 CLI 方式：`npm install -g @jackwener/opencli`；当前上游也推荐 Windows [OpenCLIApp](https://github.com/jackwener/opencli#readme)，二选一 | Chrome/Chromium、官方 Browser Bridge 扩展、所选平台登录 | `opencli doctor` 显示扩展连接，再做一次只读查询 |
| mcporter / 0.12.3 | MCP 服务发现和命令行调用 | `npm install -g mcporter`；[官方仓库](https://github.com/openclaw/mcporter) | Node 24+；按选中服务授权 | `mcporter --version`；`mcporter list`；目标服务实际只读调用 |
| Crawl4AI / 0.9.2 | 多页面抓取，可选 | `uv tool install --python 3.12 crawl4ai`，随后 `crawl4ai-setup`；[官方说明](https://github.com/unclecode/crawl4ai) | Python、下载 Chromium；提取模型仅按需配置 | `crawl4ai-doctor`；`crwl https://example.com -o markdown` |
| Firecrawl CLI / 1.21.0 | 抓取服务，可选 | `npm install -g firecrawl-cli`；[官方 CLI](https://docs.firecrawl.dev/sdks/cli) | Node；服务权限以 `firecrawl --help` 和登录流程为准 | `firecrawl --version`；按帮助执行小样本抓取，缺授权标待登录 |

首次通过 uv 安装 CLI 后，如果命令不在 PATH，按安装器提示执行 `uv tool update-shell`，重开终端再运行工具；不要把“找不到命令”误判为包安装失败。[uv 工具安装说明](https://docs.astral.sh/uv/guides/tools/#installing-tools)

Agent Reach 的安装路线采用独立环境；先阅读当前上游指南，再执行：

```powershell
# 仅在选择 Agent Reach 且未安装时执行。不会自动激活 shell。
$ReachEnv = Join-Path $env:USERPROFILE '.agent-reach-venv'
if (Test-Path -LiteralPath $ReachEnv) { throw '目标环境已存在，请检查并复用，不覆盖。' }
uv venv --python 3.12 $ReachEnv
if ($LASTEXITCODE -ne 0) { throw '创建 Agent Reach 环境失败。' }
$ReachPython = Join-Path $ReachEnv 'Scripts/python.exe'
uv pip install --python $ReachPython 'https://github.com/Panniantong/Agent-Reach/archive/main.zip'
if ($LASTEXITCODE -ne 0) { throw 'Agent Reach 安装失败。' }
$ReachCli = Join-Path $ReachEnv 'Scripts/agent-reach.exe'
& $ReachCli install --env=auto --dry-run
if ($LASTEXITCODE -ne 0) { throw '预检失败，请查看输出。' }
```

根据预检只补选中渠道的依赖，再执行 `& $ReachCli doctor`。把 `%USERPROFILE%\.agent-reach-venv\Scripts` 追加到 Windows **用户** Path（保留已有条目），重启终端及 Codex 后用 `Get-Command agent-reach` 和 `agent-reach doctor --json` 验证；如果不修改 PATH，以后使用 `& "$env:USERPROFILE\.agent-reach-venv\Scripts\agent-reach.exe" doctor --json`，并把该入口写入本机安装结果。

上游 `--safe` 会限制系统包自动安装，但仍可能写工具配置，不等同于完全只读。本仓库不默认使用 `--channels=all`。随后按 [Skill 明细](SKILLS.md) 安装其 Skill。

agent-browser 普通网页验收，每条执行成功后再下一条：

```powershell
agent-browser --session toolbox-check open https://example.com
agent-browser --session toolbox-check get title
agent-browser --session toolbox-check close
```

## 桌面、网盘和代码索引

| 工具 | 本机证据 | Windows 恢复与验收 |
|---|---|---|
| agent-desktop | CLI 1.3.1，已装核心与 macOS 平台 Skill | 安装 `npm install -g agent-desktop@1.3.1`，按[同版上游](https://github.com/vercel-labs/agent-desktop/tree/v1.3.1/skills)选择核心和 agent-desktop-windows。运行 `agent-desktop skills get platform` 确认为 Windows，再读取一个测试窗口。 |
| CodeGraph | CLI 1.6.2，配置中有 stdio MCP | 从[上游](https://github.com/colbymchenry/codegraph)安装 `npm install -g @colbymchenry/codegraph@1.6.2`。核对 `codegraph --version`，按该版帮助配置 MCP，在选定项目创建索引后查询一个符号。 |
| LinkSwift | 11 月 16 日已验收浏览器脚本 1.1.3，本次核对本地安装包 | 在 Windows 浏览器按[官方说明](https://github.com/hmjz100/LinkSwift)安装用户脚本管理器和脚本。登录自己使用的网盘，用测试文件核对菜单与下载。 |

## 飞书办公

本机 `lark-cli 1.0.100` 与 27 个 `lark-*` Skills 分别盘点；上游 Skills 数目与当前版本可能已变化，不以凑齐旧数量为验收标准。

按 [飞书 CLI 官方安装](https://github.com/larksuite/cli#installation--quick-start) 执行 `npx @larksuite/cli@latest install`。先检查 `lark-cli --version` 与 `lark-cli auth status`；需要配置时用 `lark-cli config init`，已有应用优先复用，只有明确需要新建时用 `--new`。登录运行 `lark-cli auth login`，按所选业务域授权。

随后安装 `lark-shared` 和需要的业务 Skills（例如 `lark-doc`、`lark-sheets`、`lark-base`），方法见 [Skills](SKILLS.md)。验收采用授权范围内的一次只读操作；不要为验证安装而发送消息、创建审批或修改数据。Windows 完整业务流程待新机验证。

## 视频与音频

| 工具 / 本机版本 | 安装来源 | 依赖 / 授权 | 验收 |
|---|---|---|---|
| FFmpeg / FFprobe 8.1.2 | [FFmpeg 官方下载页](https://ffmpeg.org/download.html) 的 Windows builds 链接；下载对应架构构建并把包含两个 exe 的 bin 目录加入用户 PATH | 选择的视频脚本可能依赖字体、滤镜、编码器；按其实际要求检查 | `ffmpeg -version`；`ffprobe -version`；短样本处理 |
| yt-dlp / 2026.07.04 | [官方 Releases](https://github.com/yt-dlp/yt-dlp#installation) 的 Windows exe；按 x64/ARM64选择，放入用户工具目录并加入PATH | 合并转码用 FFmpeg；当前站点可能要求 JS runtime/登录，按上游文档处理 | `yt-dlp --version`；对用户允许的链接执行 `yt-dlp --simulate <URL>` |
| 定制 batch-video-remix | [本仓归档](../custom/README.md) | Python、FFmpeg，具体依赖见 Skill | 先现有测试/短样本，不直接跑正式批次 |
| 四 Skill 视频插件 / 1.0.2 | [本仓归档与安装](../custom/README.md) | Python、FFmpeg/FFprobe，配音/字幕模型和资源按各阶段说明另备 | 结构及 smoke 与真实配音/模型全流程分开验收 |

模型、客户原素材和正式输出视频不属于工具箱同步内容。预设程序资源与业务数据的保留范围见 custom 的说明。

## 附加工具与非必装依赖

以下来自全局 npm 快照。只有存在实际用途才安装，不因原机存在就全选。

| 包 / 本机版本 | 用途与迁移安排 |
|---|---|
| `vercel` 59.1.4 | Vercel 部署；选中后 `npm install -g vercel`，`vercel --version`，通过官方登录流程连接；部署另按用户任务范围执行。[来源](https://github.com/vercel/vercel) |
| `@fission-ai/openspec` 1.5.0 | 规范工作流；选中后按上游README安装，`openspec --version`；不在所有项目自动初始化。[来源](https://github.com/Fission-AI/OpenSpec) |
| `@anthropic-ai/claude-code` 2.1.195 | 另一个AI CLI，非Codex恢复依赖；用户选中后从 [官方](https://code.claude.com/docs/en/setup)核对当前Windows安装与登录 |
| `@google/gemini-cli` 0.49.0 | 另一个AI CLI，非Codex恢复依赖；选中后按 [官方](https://github.com/google-gemini/gemini-cli)核对安装和认证 |
| `@modelcontextprotocol/server-filesystem` 2026.7.4 | 文件系统MCP；原机有包，未据此认定已启用。选中后按 [上游](https://github.com/modelcontextprotocol/servers)配置最小目录范围 |
| `@modelcontextprotocol/server-memory` 2026.7.4 | 记忆MCP；可选，不替代现有Obsidian记忆规则。[上游](https://github.com/modelcontextprotocol/servers) |
| `@modelcontextprotocol/server-github` 2025.4.8 | 旧npm GitHub MCP；新机优先现有gh能力，需要MCP时核对 [GitHub官方MCP](https://github.com/github/github-mcp-server)，不直接复刻旧包 |
| `@playwright/mcp` 0.0.77 | Playwright MCP；选中时按 [官方](https://github.com/microsoft/playwright-mcp)连接并安装需要的浏览器 |
| `@upstash/context7-mcp` 3.2.2 | 库文档MCP；选中后按 [官方](https://github.com/upstash/context7)连接、授权和查询验证 |
| `corepack` 0.35.0 | 包管理器桥接；随项目要求选择，不为普通工具安装额外配置 |
| `undici` 8.7.0 | Node HTTP库，通常由项目/工具依赖管理；无需单独恢复全局副本 |

Mac 的 NVM、mise shim、Codex App 内置 runtime、系统桌面工具和现有 Python venv 不复制到 Windows。新平台的依赖使用其原生安装方法。未逐个复核的附加工具安装细节应在选中时再读取官方来源。
