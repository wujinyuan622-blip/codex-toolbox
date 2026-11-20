# 在 Windows 上恢复 Codex 工具箱

更新：2026-11-20。默认使用 Windows 原生桌面版和 PowerShell；需要 Linux 工具时再启用 WSL2。本指南已核对官方文档，**尚未在 Windows 实机验收**。

新机首选在 Windows Codex 粘贴 [README 中的安装指令](README.md#直接发给-windows-codex)，让它按 [勾选清单](WINDOWS-CHECKLIST.md) 补装。也可在浏览器登录 GitHub，点 **Code → Download ZIP**，解压后在 Codex 中打开文件夹。第 2 节提供 Git 更新方法。

## 1. 先登录，再检查缺项

从[官方 Windows 页面](https://learn.chatgpt.com/docs/windows/windows-app)安装桌面版，登录你现有的 ChatGPT 账号并进入 Codex。官方当前文档称其为 ChatGPT desktop app，内含 Codex。使用原生代理时，把项目放在 Windows 目录，例如 `C:\Users\你的用户名\Projects`。

先打开 Plugins → Installed，看新机实际已有的插件。账号登录、插件安装、本机工具与第三方授权是不同的状态；不要假设 Mac 上的全部安装和授权已经同步，也不要无条件重装。

下面只安装检查后缺少且准备使用的工具；每条安装命令单独执行。安装后新开终端，再检查版本。[完整工具选择与来源](inventory/TOOLS.md)。

| 工具 | 先检查 | 缺少时安装 |
|---|---|---|
| Git | `git --version` | `winget install --exact --id Git.Git` |
| GitHub CLI | `gh --version` | `winget install --exact --id GitHub.cli` |
| Node.js，仅需要 Node 工具时 | `node --version` | `winget install --exact --id OpenJS.NodeJS.LTS` |
| Python，仅所选工具需要时 | 官方安装可用 `py -3.12 --version`；uv 路线用 `uv run --python 3.12 python --version` | 按所选工具要求安装对应版本，见工具清单 |

本清单的 agent-browser、mcporter 要求 **Node.js 24 或更新版本**。旧 Node 可用于原有项目，但不能据此把这两项标为可用；先选择合适的新版本再安装。

选择 uv 管理 Python 时，不假设系统存在 `py` 启动器；后续 Python 脚本使用 `uv run --python 3.12 python 脚本路径`，或已确认的解释器完整路径。Python 安装、调用和版本检查采用同一路线。

## 2. 拉取私有工具箱

GitHub CLI 使用有权访问该私有仓库的账号登录，浏览器里完成授权即可：

```powershell
gh auth login
gh auth status
```

确认登录后执行。已有目标目录时会停止，避免覆盖；已有仓库可直接打开，确认没有本地修改后再更新。

```powershell
$ErrorActionPreference = 'Stop'
$ToolboxDir = Join-Path $env:USERPROFILE 'Projects\codex-toolbox'
if (Test-Path -LiteralPath $ToolboxDir) {
    throw "目录已存在，请直接打开并检查：$ToolboxDir"
}
New-Item -ItemType Directory -Force -Path (Split-Path $ToolboxDir) | Out-Null
gh repo clone wujinyuan622-blip/codex-toolbox $ToolboxDir
if ($LASTEXITCODE -ne 0) { throw '克隆失败；请检查 GitHub 登录和私有仓库权限。' }
Set-Location -LiteralPath $ToolboxDir
```

在 Codex 中把此目录添加为项目。到 [TOOLBOX.md](TOOLBOX.md) 挑选能力，再发下面的提示词。

## 3. 给新电脑上的 Codex 这段提示词

将方括号换成你选中的名称或清单 ID；未选择的功能留待需要时安装。

```text
这是我的私人 Codex 工具箱。请阅读 README.md、TOOLBOX.md、WINDOWS.md、docs/INSTALLATION.md 和所选工具对应的 inventory 记录，然后在本机恢复我选择的工具。

本次选择：[填写插件、Skill、CLI、Agent 名称或能力包]
执行环境：Windows 原生 Codex + PowerShell；WSL2 暂不安装。

1. 检查本机实际版本、当前可用工具、Plugins 的 Installed、Skills 来源和依赖。已有且可用的跳过；仅有缓存或配置不能算可用。
2. 只处理本次选择及其必要依赖。系统自带的 Skills 无需重装；插件自带 Skills 随插件安装。独立 Skills 使用用户目录 .agents/skills，复制完整目录；同名或重复来源先比较并保留现有版本，不自动覆盖。
3. 使用清单的官方来源。安装前检查平台支持；Mac 专用项跳过并说明 Windows 替代方式。遇到未知来源、缺少素材、需要改写的 Mac 路径，记录待处理项，不把复制成功当作安装成功。
4. 登录和第三方授权在本机完成，不复制旧机器的 auth.json、密钥、Cookies、浏览器会话或整份 config.toml。现有配置按需增补，已有同名配置不覆盖。
5. 逐项做最小验证：版本、Skill 被发现、插件工具可见、MCP 连通或对应只读健康检查；涉及发消息、发布、付款的工具不使用真实业务写操作验收。
6. 将选择、安装来源与版本、操作结果、验证证据、待登录/待适配项写入 local/INSTALL-RESULT-YYYY-MM-DD.md；同日已有文件则追加本次记录。不在结果中写秘密，不提交 local/。
7. 两台电脑已有的定时任务先核对归属，不重复创建或同时执行同一发送/发布任务。完成后告诉我哪些已可用、哪些需要我登录、哪些尚不支持。
```

具体复制步骤、私人插件市场及验证标准见[安装说明](docs/INSTALLATION.md)。

## 4. 两台电脑一起使用

- **代码与工具箱**：通过 Git 同步；不同电脑并行开发时使用不同分支，开始前拉取、结束后推送。
- **登录**：在各自电脑完成。GitHub 私有仓库权限、飞书、Google、浏览器登录分别检查；不把登录文件放进仓库。
- **定时工作**：指定一台电脑负责每条任务，例如发布、采集、日报。换归属时先暂停旧电脑，再在新电脑验收后启用。
- **记忆库**：工具箱只保留使用方法与模板。私人记忆另行同步，并在新机设置本地位置，见[配置说明](config-examples/README.md)。

## 5. 可选：WSL2

只在所选工具需要 Linux 环境时使用 WSL2。在桌面版设置中切换代理后重启；集成终端的选择与代理环境独立。

Windows 原生 Codex home 是 `%USERPROFILE%\.codex`；WSL CLI 默认使用 Linux 的 `~/.codex`，不会自动共享原生环境的配置、认证和历史。本工具箱把 WSL 当作独立安装目标：分别安装依赖、登录、验证，并分别记录结果。Windows 可执行文件和路径不要直接写进 WSL 配置。[官方说明](https://learn.chatgpt.com/docs/windows/windows-app#windows-subsystem-for-linux-wsl)
