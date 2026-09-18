# 按需安装说明

更新：2026-09-18。此页描述恢复流程，不会自动安装整套工具。Windows 尚未实机验收；Mac 上已安装、源码可复制、Windows 已验证是三个不同状态。

## 选择顺序

1. 在 [TOOLBOX.md](../TOOLBOX.md) 选名称或能力包。
2. 查清单的来源、依赖与平台限制，检查本机已有项。
3. 安装必要运行时，再安装所选 CLI、插件或独立 Skill。
4. 登录后做最小验证，在 `local/` 记录结果。

系统自带的 6 个 Skills 跟随 Codex，无需另外安装。插件内的 Skills 跟随插件；独立 Skills 才按下面的目录方式处理。同名的系统、插件、独立版本可能同时出现，先比较来源再决定使用哪个，不再新增一个副本。

## 插件：先检查 Installed

在桌面版 Plugins → Installed 检查已有版本与工具是否可用；缺少的插件从对应来源搜索并安装，按提示连接外部服务。安装后开一个新任务验证。插件有缓存目录不代表它已启用、已授权或能在 Windows 运行。[官方安装说明](https://learn.chatgpt.com/docs/plugins)

市场插件优先从原市场恢复，不复制 Mac 的 `.codex/plugins/cache`。不同电脑的市场列表可能不同；找不到时先核对插件名、来源和账号权限，保留“待安装”状态。

### 本仓库的四 Skill 视频插件

插件目录位于 `custom/plugins/four-skill-video-workflow`，本地市场根是 `custom`。先阅读 `custom` 内的迁移说明，确认归档素材、缺件和运行时依赖。安装结构可迁移，通用 CLI **待 Windows 实测**；可选的 Mac CapCut GUI 路径依赖 `fcntl`、`/usr/bin/sips`，不能直接迁移到 Windows。Apple Silicon 的 MLX 配音环境也需另配 Windows 可用的 TTS。不要把这些可选路径的限制推广为整个 CLI 必然无法启动，也不要把安装成功当作视频全流程通过。批量视频 Skill 生成的 `.command` 是 Mac 入口，Windows 需核对对应 Python 入口。

需要注册本地来源时，可使用 Codex CLI。先运行 `codex --version` 和 `codex plugin marketplace --help`，当前版本有相应命令后，在工具箱根目录运行：

```powershell
codex plugin marketplace list
```

如果列表已有指向本仓库 `custom` 的来源，跳过注册。没有时单独运行：

```powershell
codex plugin marketplace add .\custom
```

命令成功后重启桌面版，打开 Plugins，选择这个本地来源并安装 `four-skill-video-workflow`。保留仓库目录位置；以后移动仓库要重新核对来源路径。`source.path` 相对市场根解析，不相对 `.agents/plugins` 文件夹解析。[官方市场说明](https://developers.openai.com/plugins/build/plugins#add-a-marketplace-from-the-cli)

如本机没有 CLI，且你选择了需要它的步骤，可按[官方 CLI 文档](https://learn.chatgpt.com/docs/codex/cli)安装；已有 Node 时可执行 `npm install -g @openai/codex`。检查安装退出码，成功后新开终端验证 `codex --version`。不要假定不同版本具有 `plugin install` 命令；插件安装仍可通过桌面界面完成。

## 独立 Skills：完整复制，已有目标跳过

官方用户级目录是 `$HOME/.agents/skills`；Windows 原生环境通常对应 `$env:USERPROFILE\.agents\skills`。官方还支持项目内 `.agents/skills`。本机旧的 `.codex/skills` 也可能已有被当前版本发现的条目，安装前一起检查。[Skills 来源与目录](https://developers.openai.com/codex/skills#where-to-save-skills)

- 有明确上游来源的通用 Skill：按清单从原来源安装，固定来源与版本。
- 本仓库保留的私人 Skill：从 `custom/skills/<目录名>` 复制完整目录，包含脚本、引用、模板。
- 依赖另一个 Skill 的相对路径或插件根资源时：保留其原包结构，不单独抽取 `SKILL.md`。

下例仅安装本仓库的 `mediacrawler`；**它只复制 Skill，不安装 MediaCrawler 程序或登录账号**。运行前先根据清单和 Skills 选择器确认没有同名插件/系统来源。其他已选择的私人 Skill 可替换 `$SkillName`，目录应确实存在。

```powershell
# 在 codex-toolbox 仓库根目录运行。
$ErrorActionPreference = 'Stop'
$SkillName = 'mediacrawler'
$Source = Join-Path (Get-Location) "custom\skills\$SkillName"
$SkillsRoot = Join-Path $env:USERPROFILE '.agents\skills'
$Target = Join-Path $SkillsRoot $SkillName
$LegacyTarget = Join-Path $env:USERPROFILE ".codex\skills\$SkillName"
if (-not (Test-Path -LiteralPath (Join-Path $Source 'SKILL.md') -PathType Leaf)) {
    throw "来源不完整或当前目录不对：$Source"
}
if ((Test-Path -LiteralPath $Target) -or (Test-Path -LiteralPath $LegacyTarget)) {
    Write-Host '跳过：已存在同目录名的 Skill，请先比较来源和版本。'
} else {
    New-Item -ItemType Directory -Force -Path $SkillsRoot | Out-Null
    Copy-Item -LiteralPath $Source -Destination $Target -Recurse -Force -ErrorAction Stop
    if (-not (Test-Path -LiteralPath (Join-Path $Target 'SKILL.md') -PathType Leaf)) {
        throw '复制未通过检查，请检查目标目录；不要继续标记为可用。'
    }
    Write-Host "已复制，仍需依赖和发现验证：$Target"
}
```

复制失败时可能留下部分目标目录；先检查完整性，不能把下一次的“目标已存在”当成成功。遇同名不同内容保留两份的备份，不直接覆盖活跃目录；由使用者选择来源后再更新。若存在符号链接，需要复制其真实资源或在 Windows 重建有效链接。

## MCP、CLI 与专业 Agent

- **MCP**：优先使用所选插件自带的连接；已有同一服务时不重复添加。确需独立 MCP 时按[安全片段与路径说明](../config-examples/README.md)只增补该服务，随后检查连通与工具列表。
- **CLI**：使用 [TOOLS.md](../inventory/TOOLS.md) 的官方来源、版本约束与验证命令。`--version` 只证明程序能启动，认证和具体功能仍需验证。
- **专业 Agent**：按清单恢复被选中的角色配置与对应指令文件。将角色文件放进新机目录，逐个增补配置引用，先确认角色能被当前会话发现。不要复制指向 `/Users/...` 的旧路径或整份 Mac `config.toml`。

## 验收与本地结果

| 对象 | 最小验收 | 未满足时记录 |
|---|---|---|
| Skill | 新任务能发现该 Skill，引用文件存在，所需命令可运行 | 已复制／待依赖／待适配 |
| 插件 | Installed 中存在，新任务有对应 Skills/MCP 工具 | 已安装／待启用／待登录 |
| MCP | 连接成功并完成一个只读调用 | 已配置／待连通／待登录 |
| CLI | 版本符合要求，再通过只读健康检查 | 已安装／待依赖／待登录 |
| Agent | 角色配置及指令加载成功，完成无业务副作用的小任务 | 已配置／待适配 |
| 工作流 | 在测试输入上完成一次预期结果 | 待素材／待端到端验证 |

结果写在 `local/INSTALL-RESULT-YYYY-MM-DD.md`，该目录不提交 Git。保留以下信息即可：

```markdown
# 本机安装结果
日期：YYYY-MM-DD
环境：Windows 原生 / WSL2（分别记录）
Codex 版本：
本次选择：

| 项目 | 来源与版本 | 本次操作 | 验证结果 | 下一步 |
|---|---|---|---|---|
| 示例 | 原来源 / 版本 | 安装 / 已有跳过 | 可用 / 待登录 / 待适配 | 无 / 待办 |
```

不记录密钥、认证文件、Cookie 或完整环境变量。GitHub、飞书、Google 等在新机正常登录。定时发送、发布、同步先指定运行电脑，切换时先停旧任务再启用新任务。
