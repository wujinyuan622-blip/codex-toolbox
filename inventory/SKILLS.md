# Skills 选装清单

快照：2026-11-20。共 **87 个本地 SKILL.md 文件**：系统内置 5 个、非系统独立文件 82 个；按 frontmatter 名称去重后 86 个。`~/.codex/skills` 有 45 个、`~/.agents/skills` 有 42 个。插件附带的 Skill 单独见 [插件清单](PLUGINS.md)。完整机器可读记录见 [skills.json](skills.json)。

## 怎么选

先选任务，再选一个主要入口。系统内置保持 Codex 管理；第三方优先从公开源单项安装；本机改写用本仓脱敏快照。`openai-docs`、`pdf`、`figma-use`、`systematic-debugging` 有重复或重叠入口，详见对应条目。安装后重新检查当前会话可见性，再做条目中的最小验收。

“本地存在”不代表当前会话已加载；“上游路径可访问”不代表 Windows 运行成功。所有 Windows 状态均是依赖检查或迁移判断，本次没有 Windows 实机验收。API 授权、账户额度和业务数据不在本仓。

## 通用安装配方

先按 [安装指南](../docs/INSTALLATION.md) 建立基础环境。以下 PowerShell 配方仅展示所选项，不会自动安装全部工具。示例统一使用 `%USERPROFILE%\.agents\skills`；如已有其他约定，可改 `$SkillRoot`，但同名 Skill 只维护一份。

### S0：系统内置

安装 / 更新 Windows Codex 后，由应用提供当前版本。不要用旧 Mac `.system` 覆盖新机。某个系统 Skill 没出现时，先确认版本与当前会话工具暴露。

### S1：从可验证仓库安装一个 Skill

安装器来自 [openai/skills](https://github.com/openai/skills/tree/main/skills/.system/skill-installer)。不假定 Windows 应用内部存在固定可读路径。可先在选定的空目录克隆官方仓库，再设置变量：

```powershell
# 若此目录已经存在，先核对来源；不要覆盖已有目录。
$InstallerRepo = Join-Path $env:USERPROFILE "codex-skill-installer"
if (Test-Path -LiteralPath $InstallerRepo) { throw "安装器目录已存在，请先核对来源或另选空目录" }
git clone --depth 1 https://github.com/openai/skills.git "$InstallerRepo"
if ($LASTEXITCODE -ne 0) { throw "获取官方安装器失败" }
# uv 路线：定位真正的 Python 可执行文件，不假定存在 py 启动器或裸 python。
$ToolboxPython = (uv python find 3.12).Trim()
if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $ToolboxPython)) { throw "请先按安装指南配置 Python 3.12" }
$SkillInstaller = Join-Path $InstallerRepo "skills/.system/skill-installer/scripts/install-skill-from-github.py"
if (-not (Test-Path -LiteralPath $SkillInstaller)) { throw "官方安装器路径需按当前仓库重新确认" }
$SkillRoot = Join-Path $env:USERPROFILE ".agents/skills"
New-Item -ItemType Directory -Force -Path $SkillRoot | Out-Null
& "$ToolboxPython" "$SkillInstaller" --help
```

使用 Python 官方安装器的用户，可将 `$ToolboxPython` 改为经过核验的 `python.exe` 完整路径。执行单项命令前，也检查 `%USERPROFILE%\.codex\skills` 和已启用插件是否已提供同名能力；已有时先比较再选择。

下面每项给出完整命令。固定 `--ref` 是本次确认的上游版本，并不宣称它是 Mac 当时安装的版本；JSON 保留本地与上游 SKILL.md 哈希比对。若标注来源路径待核实，先修正来源再安装。安装器遇到已存在的目标目录会停止；比较差异后再决定更新。

### S2：复制本仓脱敏快照

先读取 [自定义资源说明](../custom/README.md) 和 [安全复制流程](../docs/INSTALLATION.md)。在仓库根目录定义变量，然后只运行所选条目的命令：

```powershell
$ToolboxRoot = (Get-Location).Path
$SkillRoot = Join-Path $env:USERPROFILE ".agents/skills"
New-Item -ItemType Directory -Force -Path $SkillRoot | Out-Null
```

复制命令检查目标是否已存在，存在时停止。只复制所选 Skill 目录，不复制 `config.toml`、授权文件、虚拟环境或整个 `.codex`。

## 逐项明细

<a id="november-skills"></a>

### 11 月新增（9）

使用下表时先检查系统与已安装来源。广告子项依赖主 Skill 的 Python 核心和共用资源。两项公司集成从私有仓库的同一提交恢复，全目录已与 Mac 逐文件比对。若用 GitHub CLI 为 Git 提供 HTTPS 凭据，先在 Windows 运行 `gh auth login` 和 `gh auth setup-git`；也可以在浏览器用有权限的账号下载该提交的 ZIP，解压后仅复制所选 Skill。

#### codex-ads · ads

广告分析入口、核心校验和共用政策。[恢复来源](https://github.com/AgriciDaniel/claude-ads/tree/fc3908e786c318776df89a3a098333da377364be/ads)

使用 inventory/ads-layout.json 的固定提交和文件映射恢复所选目录；子项同时选择 ads。 前置条件为Python 3.12，共用 ads 目录。Windows 待样例验收。验收方式为在独立环境中按文件映射校验 SHA256，再运行 python -m claude_ads_core --version（PYTHONPATH 指向 ads/scripts）。

[固定文件映射](ads-layout.json) 列出 124 个上游文件。下载或签出该版本源码，在临时空目录按每行的 source → destination 组装，再按 sha256 核对原始字节。只为选择的目录拷贝文件，保留上游 LICENSE。核对成功后按 S2 的防覆盖步骤将整目录放入用户 Skills。Git 在 Windows 自动转换换行会改变摘要，可下载该提交 ZIP 或以 git -c core.autocrlf=false clone 签出。

#### codex-ads-amazon · ads-amazon

Amazon 广告只读审计。[恢复来源](https://github.com/AgriciDaniel/claude-ads/tree/fc3908e786c318776df89a3a098333da377364be/skills/ads-amazon)

使用 inventory/ads-layout.json 的固定提交和文件映射恢复所选目录；子项同时选择 ads。 前置条件为Python 3.12，共用 ads 目录。Windows 待样例验收。验收方式为在独立环境中按文件映射校验 SHA256，再运行 python -m claude_ads_core --version（PYTHONPATH 指向 ads/scripts）。

#### codex-ads-report · ads-report

生成广告分析报告。[恢复来源](https://github.com/AgriciDaniel/claude-ads/tree/fc3908e786c318776df89a3a098333da377364be/skills/ads-report)

使用 inventory/ads-layout.json 的固定提交和文件映射恢复所选目录；子项同时选择 ads。 前置条件为Python 3.12，共用 ads 目录。Windows 待样例验收。验收方式为在独立环境中按文件映射校验 SHA256，再运行 python -m claude_ads_core --version（PYTHONPATH 指向 ads/scripts）。

#### codex-ads-validate · ads-validate

检查广告数据与分析结果的格式。[恢复来源](https://github.com/AgriciDaniel/claude-ads/tree/fc3908e786c318776df89a3a098333da377364be/skills/ads-validate)

使用 inventory/ads-layout.json 的固定提交和文件映射恢复所选目录；子项同时选择 ads。 前置条件为Python 3.12，共用 ads 目录。Windows 待样例验收。验收方式为在独立环境中按文件映射校验 SHA256，再运行 python -m claude_ads_core --version（PYTHONPATH 指向 ads/scripts）。

#### codex-agent-desktop · agent-desktop

用系统辅助功能读取与操作桌面应用。[恢复来源](https://github.com/vercel-labs/agent-desktop/tree/b0b7277bea09b770ef9d1fb45aad667bc432cd57/skills/agent-desktop)

先安装 agent-desktop，再用 S1 安装核心 Skill 和目标平台 Skill。 前置条件为agent-desktop CLI、桌面访问权限。上游提供 Windows 平台指南，目标机待读取界面验证。验收方式为agent-desktop --version；agent-desktop skills get platform；在测试应用读取一次界面。

```powershell
& "$ToolboxPython" "$SkillInstaller" --repo vercel-labs/agent-desktop --path skills/agent-desktop --ref b0b7277bea09b770ef9d1fb45aad667bc432cd57 --dest "$SkillRoot"
```

#### codex-agent-desktop-macos · agent-desktop-macos

macOS 桌面自动化平台指南。[恢复来源](https://github.com/vercel-labs/agent-desktop/tree/b0b7277bea09b770ef9d1fb45aad667bc432cd57/skills/agent-desktop-macos)

先安装 agent-desktop，再用 S1 安装核心 Skill 和目标平台 Skill。 前置条件为agent-desktop CLI、桌面访问权限。Windows 使用同版 skills/agent-desktop-windows，跳过本条 Mac 专项。验收方式为agent-desktop --version；agent-desktop skills get platform；在测试应用读取一次界面。

[Windows 对应 Skill](https://github.com/vercel-labs/agent-desktop/tree/b0b7277bea09b770ef9d1fb45aad667bc432cd57/skills/agent-desktop-windows)。在 S1 命令中使用相同仓库和提交，将路径改为 skills/agent-desktop-windows。

#### codex-linyuan-certificate-authenticator · linyuan-certificate-authenticator

内网工作台员工 HTTPS 首次接入指南。[恢复来源](https://github.com/wujinyuan622-blip/linyuan-ai-studio/tree/ce8452b4fd2f23d3f248a07761821aaed62fb46e/skills/linyuan-certificate-authenticator)

从有权访问的私有仓库取得固定提交，复制完整目录；已有 GitHub 登录时也可用下列 Git 方式。 前置条件为私有 GitHub 仓库访问权；飞书或证书接入按目标项目配置。说明/脚本可迁移，原项目中的示例路径请按目标项目替换。验收方式为新会话能读出 Skill 和所有相对引用；用测试项目检查接入步骤。

```powershell
& "$ToolboxPython" "$SkillInstaller" --repo wujinyuan622-blip/linyuan-ai-studio --path skills/linyuan-certificate-authenticator --ref ce8452b4fd2f23d3f248a07761821aaed62fb46e --method git --dest "$SkillRoot"
```

#### codex-linyuan-feishu-approval · linyuan-feishu-approval

将员工注册审核、自助改密与通知流程接入项目。[恢复来源](https://github.com/wujinyuan622-blip/linyuan-ai-studio/tree/ce8452b4fd2f23d3f248a07761821aaed62fb46e/skills/linyuan-feishu-approval)

从有权访问的私有仓库取得固定提交，复制完整目录；已有 GitHub 登录时也可用下列 Git 方式。 前置条件为私有 GitHub 仓库访问权；飞书或证书接入按目标项目配置。说明/脚本可迁移，原项目中的示例路径请按目标项目替换。验收方式为新会话能读出 Skill 和所有相对引用；用测试项目检查接入步骤。

```powershell
& "$ToolboxPython" "$SkillInstaller" --repo wujinyuan622-blip/linyuan-ai-studio --path skills/linyuan-feishu-approval --ref ce8452b4fd2f23d3f248a07761821aaed62fb46e --method git --dest "$SkillRoot"
```

#### codex-linyuan-release-check · linyuan-release-check

验证公司工具改动的测试、发布和交付结果。[恢复来源](../custom/skills/linyuan-release-check/SKILL.md)

按 S2 从本仓复制完整目录，已有同名项先核对。 前置条件为无附加 CLI；按目标项目验收。文字规则可迁移。验收方式为对测试项目的改动生成交付检查项。



### 系统内置（5）


#### codex-system-imagegen · imagegen

- 用途：生成或编辑图片、插画和产品视觉素材。
- 本机来源位置：`~/.codex/skills/.system/imagegen/SKILL.md`。
- 来源：Codex .system 内置目录；由安装或更新 Codex 提供，保持系统管理。
- 依赖：当前会话可调用图片生成工具；按账户能力提供。
- Windows：依赖 Windows 会话是否提供图片工具；未做 Windows 实测。
- 验收：确认图片工具可用；需要验证时生成一张测试图。
- 安装配方：S0；不单独安装。安装 / 更新 Windows Codex 后查看当前会话；不要复制旧 .system 目录。

#### codex-system-openai-docs · openai-docs

- 用途：核对 Codex / OpenAI 产品与 API 官方资料。
- 本机来源位置：`~/.codex/skills/.system/openai-docs/SKILL.md`。
- 来源：Codex .system 内置目录；由安装或更新 Codex 提供，保持系统管理。
- 依赖：联网访问官方文档；手册辅助脚本需要 Node.js。
- Windows：文本工作流可迁移；所需运行时 / 服务重新配置；Windows 未实测。
- 验收：查询一个 Codex 设置问题，返回可访问的官方来源链接。
- 取舍：系统内置和独立版同名且内容不同；新机优先系统版，避免同时安装独立版。
- 安装配方：S0；不单独安装。安装 / 更新 Windows Codex 后查看当前会话；不要复制旧 .system 目录。

#### codex-system-review-agent · review-agent

- 用途：只读代码缺陷审查。
- 本机来源位置：`~/.codex/skills/.system/review-agent/SKILL.md`。
- 来源：Codex .system 内置目录；由安装或更新 Codex 提供，保持系统管理。
- 依赖：Git（审查差异时）；无额外必需服务。
- Windows：文本工作流可迁移；所需运行时 / 服务重新配置；Windows 未实测。
- 验收：对一份小型 Git diff 做只读审查，结果可定位到文件行。
- 取舍：磁盘中存在，但盘点会话的 Skills 列表未显式展示；按新机会话实际暴露判断。
- 安装配方：S0；不单独安装。安装 / 更新 Windows Codex 后查看当前会话；不要复制旧 .system 目录。

#### codex-system-skill-creator · skill-creator

- 用途：创建或维护 Skill。
- 本机来源位置：`~/.codex/skills/.system/skill-creator/SKILL.md`。
- 来源：Codex .system 内置目录；由安装或更新 Codex 提供，保持系统管理。
- 依赖：Python（使用辅助校验脚本时）。
- Windows：文本工作流可迁移；所需运行时 / 服务重新配置；Windows 未实测。
- 验收：创建临时 Skill 并运行其校验入口。
- 安装配方：S0；不单独安装。安装 / 更新 Windows Codex 后查看当前会话；不要复制旧 .system 目录。

#### codex-system-skill-installer · skill-installer

- 用途：从可信 GitHub 仓库按需安装 Skill。
- 本机来源位置：`~/.codex/skills/.system/skill-installer/SKILL.md`。
- 来源：Codex .system 内置目录；由安装或更新 Codex 提供，保持系统管理。
- 依赖：Python 3；Git（下载失败时回退）；私有源需 GitHub 授权。
- Windows：文本工作流可迁移；所需运行时 / 服务重新配置；Windows 未实测。
- 验收：运行安装器 --help；试装一个所选 Skill 后确认新会话可见。
- 安装配方：S0；不单独安装。安装 / 更新 Windows Codex 后查看当前会话；不要复制旧 .system 目录。

### 系统与工作流（5）


#### codex-define-goal · define-goal

- 用途：把任务整理成明确目标和验收条件。
- 本机来源位置：`~/.codex/skills/define-goal/SKILL.md`。
- 重装源：[openai/skills](https://github.com/openai/skills/tree/49f948faa9258a0c61caceaf225e179651397431/skills/.curated/define-goal)，目录 `skills/.curated/define-goal`；SKILL.md accessible；本地 SKILL.md 与本次上游版本一致。
- 来源证据：2026-09-18 GitHub 官方 curated 目录确认同名安装源；本机原安装记录缺失，是否同版另见哈希比对。
- 依赖：Codex goal 工具（如当前版本提供）；无第三方服务。
- Windows：文本工作流可迁移；所需运行时 / 服务重新配置；Windows 未实测。
- 验收：将示例任务整理成明确目标、范围和验收条件。
- 安装配方：S1；按固定源版本单项安装；此命令重新取得上游版本，不保证与本机历史副本完全相同。

```powershell
& "$ToolboxPython" "$SkillInstaller" --repo openai/skills --path skills/.curated/define-goal --ref 49f948faa9258a0c61caceaf225e179651397431 --name define-goal --dest "$SkillRoot"
```

#### codex-find-skills · find-skills

- 用途：搜索和挑选适用的 Skill。
- 本机来源位置：`~/.codex/skills/find-skills/SKILL.md`。
- 重装源：[vercel-labs/skills](https://github.com/vercel-labs/skills/tree/7407f3893ad4dceab546ac002c3ef806e4000c73/skills/find-skills)，目录 `skills/find-skills`；SKILL.md accessible；本地 SKILL.md 与本次上游版本一致。
- 来源证据：2026-09-18 核对上游同名 Skill；本机原安装记录缺失。
- 依赖：Node.js / npx；联网查阅可信 Skill 来源。
- Windows：文本工作流可迁移；所需运行时 / 服务重新配置；Windows 未实测。
- 验收：查找一个指定能力，返回源仓库和选装项而不批量安装。
- 安装配方：S1；按固定源版本单项安装；此命令重新取得上游版本，不保证与本机历史副本完全相同。

```powershell
& "$ToolboxPython" "$SkillInstaller" --repo vercel-labs/skills --path skills/find-skills --ref 7407f3893ad4dceab546ac002c3ef806e4000c73 --name find-skills --dest "$SkillRoot"
```

#### codex-karpathy-guidelines · karpathy-guidelines

- 用途：控制代码改动范围并落实验证。
- 本机来源位置：`~/.codex/skills/karpathy-guidelines/SKILL.md`。
- 重装源：[custom/skills/karpathy-guidelines](../custom/skills/karpathy-guidelines)；本机副本经脱敏归档；原始 Skill 来源或改写范围见 custom/README.md。
- 依赖：无额外必需 CLI / 服务。
- Windows：文本工作流可迁移；所需运行时 / 服务重新配置；Windows 未实测。
- 验收：审查一个小改动，列出必要修改和可运行验证。
- 安装配方：S2；使用本仓脱敏快照，先读 custom/README.md；目标已存在时停止，不覆盖。

```powershell
$dest = Join-Path $SkillRoot "karpathy-guidelines"; $legacy = Join-Path $env:USERPROFILE ".codex/skills/karpathy-guidelines"; if ((Test-Path -LiteralPath $dest) -or (Test-Path -LiteralPath $legacy)) { throw "目标或旧路径已存在，请先比较，不覆盖" }; Copy-Item -LiteralPath (Join-Path $ToolboxRoot "custom/skills/karpathy-guidelines") -Destination $dest -Recurse -ErrorAction Stop; if (-not (Test-Path -LiteralPath (Join-Path $dest "SKILL.md"))) { throw "复制未通过 SKILL.md 检查" }
```

#### codex-openai-docs · openai-docs

- 用途：核对 Codex / OpenAI 产品与 API 官方资料。
- 本机来源位置：`~/.codex/skills/openai-docs/SKILL.md`。
- 重装源：[openai/skills](https://github.com/openai/skills/tree/49f948faa9258a0c61caceaf225e179651397431/skills/.curated/openai-docs)，目录 `skills/.curated/openai-docs`；SKILL.md accessible；本地 SKILL.md 与本次上游版本一致。
- 来源证据：2026-09-18 GitHub 官方 curated 目录确认同名安装源；本机原安装记录缺失，是否同版另见哈希比对。
- 依赖：联网访问官方文档；手册辅助脚本需要 Node.js。
- Windows：文本工作流可迁移；所需运行时 / 服务重新配置；Windows 未实测。
- 验收：查询一个 Codex 设置问题，返回可访问的官方来源链接。
- 取舍：系统内置和独立版同名且内容不同；新机优先系统版，避免同时安装独立版。
- 安装配方：S1；按固定源版本单项安装；此命令重新取得上游版本，不保证与本机历史副本完全相同。

```powershell
& "$ToolboxPython" "$SkillInstaller" --repo openai/skills --path skills/.curated/openai-docs --ref 49f948faa9258a0c61caceaf225e179651397431 --name openai-docs --dest "$SkillRoot"
```

#### agents-grilling · grilling

- 用途：逐层检验计划与关键假设。
- 本机来源位置：`~/.agents/skills/grilling/SKILL.md`。
- 重装源：[mattpocock/skills](https://github.com/mattpocock/skills/tree/74ca5fe077456a0b3b2f5310cf9430999fd0b5fd/skills/productivity/grilling)，目录 `skills/productivity/grilling`；SKILL.md accessible；本地 SKILL.md 与本次上游版本不同。
- 来源证据：~/.agents/.skill-lock.json 记录 source/sourceUrl/skillPath；原安装时间 2026-07-29。
- 依赖：无额外必需 CLI；实时研究或实际项目运行时按任务需要提供。
- Windows：文本工作流可迁移；所需运行时 / 服务重新配置；Windows 未实测。
- 验收：对示例方案找出待验证假设。
- 安装配方：S1；按固定源版本单项安装；此命令重新取得上游版本，不保证与本机历史副本完全相同。

```powershell
& "$ToolboxPython" "$SkillInstaller" --repo mattpocock/skills --path skills/productivity/grilling --ref 74ca5fe077456a0b3b2f5310cf9430999fd0b5fd --name grilling --dest "$SkillRoot"
```

### 开发与安全（22）


#### codex-cloudflare-deploy · cloudflare-deploy

- 用途：部署 Cloudflare Workers / Pages 项目。
- 本机来源位置：`~/.codex/skills/cloudflare-deploy/SKILL.md`。
- 重装源：[openai/skills](https://github.com/openai/skills/tree/49f948faa9258a0c61caceaf225e179651397431/skills/.curated/cloudflare-deploy)，目录 `skills/.curated/cloudflare-deploy`；SKILL.md accessible；本地 SKILL.md 与本次上游版本一致。
- 来源证据：2026-09-18 GitHub 官方 curated 目录确认同名安装源；本机原安装记录缺失，是否同版另见哈希比对。
- 依赖：Node.js / npm；Wrangler CLI；Cloudflare 重新登录或本机令牌。
- Windows：文本工作流可迁移；所需运行时 / 服务重新配置；Windows 未实测。
- 验收：Wrangler 身份检查；只在另行要求部署时创建预览。
- 安装配方：S1；按固定源版本单项安装；此命令重新取得上游版本，不保证与本机历史副本完全相同。

```powershell
& "$ToolboxPython" "$SkillInstaller" --repo openai/skills --path skills/.curated/cloudflare-deploy --ref 49f948faa9258a0c61caceaf225e179651397431 --name cloudflare-deploy --dest "$SkillRoot"
```

#### codex-figma-implement-design · figma-implement-design

- 用途：将 Figma 设计实现为前端代码。
- 本机来源位置：`~/.codex/skills/figma-implement-design/SKILL.md`。
- 重装源：[openai/skills](https://github.com/openai/skills/tree/49f948faa9258a0c61caceaf225e179651397431/skills/.curated/figma-implement-design)，目录 `skills/.curated/figma-implement-design`；SKILL.md accessible；本地 SKILL.md 与本次上游版本一致。
- 来源证据：2026-09-18 GitHub 官方 curated 目录确认同名安装源；本机原安装记录缺失，是否同版另见哈希比对。
- 依赖：Figma 插件 / MCP；Figma 账户和目标文件权限；项目运行时。
- Windows：文本工作流可迁移；所需运行时 / 服务重新配置；Windows 未实测。
- 验收：读取一个有权限的设计节点并取到尺寸 / 组件信息。
- 取舍：与 Figma 插件的设计转代码工作流重叠；选定一个主要入口。
- 安装配方：S1；按固定源版本单项安装；此命令重新取得上游版本，不保证与本机历史副本完全相同。

```powershell
& "$ToolboxPython" "$SkillInstaller" --repo openai/skills --path skills/.curated/figma-implement-design --ref 49f948faa9258a0c61caceaf225e179651397431 --name figma-implement-design --dest "$SkillRoot"
```

#### codex-figma-use · figma-use

- 用途：通过 Figma 工具读取或修改设计文件。
- 本机来源位置：`~/.codex/skills/figma-use/SKILL.md`。
- 重装源：[openai/skills](https://github.com/openai/skills/tree/49f948faa9258a0c61caceaf225e179651397431/skills/.curated/figma-use)，目录 `skills/.curated/figma-use`；SKILL.md accessible；本地 SKILL.md 与本次上游版本一致。
- 来源证据：2026-09-18 GitHub 官方 curated 目录确认同名安装源；本机原安装记录缺失，是否同版另见哈希比对。
- 依赖：Figma 插件 / MCP；Figma 账户和目标文件权限。
- Windows：文本工作流可迁移；所需运行时 / 服务重新配置；Windows 未实测。
- 验收：只读查询一个有权限文件的节点信息。
- 取舍：与 Figma 插件的 figma-use 重叠；优先随插件版本使用。
- 安装配方：S1；按固定源版本单项安装；此命令重新取得上游版本，不保证与本机历史副本完全相同。

```powershell
& "$ToolboxPython" "$SkillInstaller" --repo openai/skills --path skills/.curated/figma-use --ref 49f948faa9258a0c61caceaf225e179651397431 --name figma-use --dest "$SkillRoot"
```

#### codex-gh-address-comments · gh-address-comments

- 用途：读取并处理 GitHub PR 审查意见。
- 本机来源位置：`~/.codex/skills/gh-address-comments/SKILL.md`。
- 重装源：[openai/skills](https://github.com/openai/skills/tree/49f948faa9258a0c61caceaf225e179651397431/skills/.curated/gh-address-comments)，目录 `skills/.curated/gh-address-comments`；SKILL.md accessible；本地 SKILL.md 与本次上游版本一致。
- 来源证据：2026-09-18 GitHub 官方 curated 目录确认同名安装源；本机原安装记录缺失，是否同版另见哈希比对。
- 依赖：Git；GitHub CLI；新机 gh auth login；Python（附带脚本）。
- Windows：文本工作流可迁移；所需运行时 / 服务重新配置；Windows 未实测。
- 验收：gh auth status；只读列出一个已有 PR 的审查意见。
- 安装配方：S1；按固定源版本单项安装；此命令重新取得上游版本，不保证与本机历史副本完全相同。

```powershell
& "$ToolboxPython" "$SkillInstaller" --repo openai/skills --path skills/.curated/gh-address-comments --ref 49f948faa9258a0c61caceaf225e179651397431 --name gh-address-comments --dest "$SkillRoot"
```

#### codex-gh-fix-ci · gh-fix-ci

- 用途：定位 GitHub Actions 检查失败。
- 本机来源位置：`~/.codex/skills/gh-fix-ci/SKILL.md`。
- 重装源：[openai/skills](https://github.com/openai/skills/tree/49f948faa9258a0c61caceaf225e179651397431/skills/.curated/gh-fix-ci)，目录 `skills/.curated/gh-fix-ci`；SKILL.md accessible；本地 SKILL.md 与本次上游版本一致。
- 来源证据：2026-09-18 GitHub 官方 curated 目录确认同名安装源；本机原安装记录缺失，是否同版另见哈希比对。
- 依赖：Git；GitHub CLI；仓库读取权限；Python（附带脚本）。
- Windows：文本工作流可迁移；所需运行时 / 服务重新配置；Windows 未实测。
- 验收：gh auth status；只读查询一次指定 PR 的检查结果。
- 安装配方：S1；按固定源版本单项安装；此命令重新取得上游版本，不保证与本机历史副本完全相同。

```powershell
& "$ToolboxPython" "$SkillInstaller" --repo openai/skills --path skills/.curated/gh-fix-ci --ref 49f948faa9258a0c61caceaf225e179651397431 --name gh-fix-ci --dest "$SkillRoot"
```

#### codex-jupyter-notebook · jupyter-notebook

- 用途：创建和维护 Jupyter 笔记本。
- 本机来源位置：`~/.codex/skills/jupyter-notebook/SKILL.md`。
- 重装源：[openai/skills](https://github.com/openai/skills/tree/49f948faa9258a0c61caceaf225e179651397431/skills/.curated/jupyter-notebook)，目录 `skills/.curated/jupyter-notebook`；SKILL.md accessible；本地 SKILL.md 与本次上游版本一致。
- 来源证据：2026-09-18 GitHub 官方 curated 目录确认同名安装源；本机原安装记录缺失，是否同版另见哈希比对。
- 依赖：Python；Jupyter（实际运行 notebook 时）。
- Windows：文本工作流可迁移；所需运行时 / 服务重新配置；Windows 未实测。
- 验收：生成临时 notebook，能在 Jupyter 中打开并执行一个单元格。
- 安装配方：S1；按固定源版本单项安装；此命令重新取得上游版本，不保证与本机历史副本完全相同。

```powershell
& "$ToolboxPython" "$SkillInstaller" --repo openai/skills --path skills/.curated/jupyter-notebook --ref 49f948faa9258a0c61caceaf225e179651397431 --name jupyter-notebook --dest "$SkillRoot"
```

#### codex-netlify-deploy · netlify-deploy

- 用途：部署和检查 Netlify 网站。
- 本机来源位置：`~/.codex/skills/netlify-deploy/SKILL.md`。
- 重装源：[openai/skills](https://github.com/openai/skills/tree/49f948faa9258a0c61caceaf225e179651397431/skills/.curated/netlify-deploy)，目录 `skills/.curated/netlify-deploy`；SKILL.md accessible；本地 SKILL.md 与本次上游版本一致。
- 来源证据：2026-09-18 GitHub 官方 curated 目录确认同名安装源；本机原安装记录缺失，是否同版另见哈希比对。
- 依赖：Node.js / npm；Netlify CLI；Netlify 重新授权。
- Windows：文本工作流可迁移；所需运行时 / 服务重新配置；Windows 未实测。
- 验收：netlify status；只在要求时执行预览部署。
- 安装配方：S1；按固定源版本单项安装；此命令重新取得上游版本，不保证与本机历史副本完全相同。

```powershell
& "$ToolboxPython" "$SkillInstaller" --repo openai/skills --path skills/.curated/netlify-deploy --ref 49f948faa9258a0c61caceaf225e179651397431 --name netlify-deploy --dest "$SkillRoot"
```

#### codex-playwright · playwright

- 用途：用 Playwright 自动化浏览器流程。
- 本机来源位置：`~/.codex/skills/playwright/SKILL.md`。
- 重装源：[openai/skills](https://github.com/openai/skills/tree/49f948faa9258a0c61caceaf225e179651397431/skills/.curated/playwright)，目录 `skills/.curated/playwright`；SKILL.md accessible；本地 SKILL.md 与本次上游版本一致。
- 来源证据：2026-09-18 GitHub 官方 curated 目录确认同名安装源；本机原安装记录缺失，是否同版另见哈希比对。
- 依赖：Node.js / npm；Playwright CLI；浏览器二进制；附带 .sh 包装器另需 Bash。
- Windows：CLI 可重新安装；.sh 包装器用 Git Bash / WSL 或改用原生命令；未实测。
- 验收：运行 CLI --help；打开 example.com 并读取标题。
- 安装配方：S1；按固定源版本单项安装；此命令重新取得上游版本，不保证与本机历史副本完全相同。

```powershell
& "$ToolboxPython" "$SkillInstaller" --repo openai/skills --path skills/.curated/playwright --ref 49f948faa9258a0c61caceaf225e179651397431 --name playwright --dest "$SkillRoot"
```

#### codex-security-best-practices · security-best-practices

- 用途：检查 Python / JS / TS / Go 安全实践。
- 本机来源位置：`~/.codex/skills/security-best-practices/SKILL.md`。
- 重装源：[openai/skills](https://github.com/openai/skills/tree/49f948faa9258a0c61caceaf225e179651397431/skills/.curated/security-best-practices)，目录 `skills/.curated/security-best-practices`；SKILL.md accessible；本地 SKILL.md 与本次上游版本一致。
- 来源证据：2026-09-18 GitHub 官方 curated 目录确认同名安装源；本机原安装记录缺失，是否同版另见哈希比对。
- 依赖：目标代码库；无额外必需服务。
- Windows：文本工作流可迁移；所需运行时 / 服务重新配置；Windows 未实测。
- 验收：审查一段测试代码，给出与语言匹配的可定位发现。
- 安装配方：S1；按固定源版本单项安装；此命令重新取得上游版本，不保证与本机历史副本完全相同。

```powershell
& "$ToolboxPython" "$SkillInstaller" --repo openai/skills --path skills/.curated/security-best-practices --ref 49f948faa9258a0c61caceaf225e179651397431 --name security-best-practices --dest "$SkillRoot"
```

#### codex-security-threat-model · security-threat-model

- 用途：梳理代码库资产、信任边界与威胁。
- 本机来源位置：`~/.codex/skills/security-threat-model/SKILL.md`。
- 重装源：[openai/skills](https://github.com/openai/skills/tree/49f948faa9258a0c61caceaf225e179651397431/skills/.curated/security-threat-model)，目录 `skills/.curated/security-threat-model`；SKILL.md accessible；本地 SKILL.md 与本次上游版本一致。
- 来源证据：2026-09-18 GitHub 官方 curated 目录确认同名安装源；本机原安装记录缺失，是否同版另见哈希比对。
- 依赖：目标代码库与部署上下文；无额外必需服务。
- Windows：文本工作流可迁移；所需运行时 / 服务重新配置；Windows 未实测。
- 验收：为一个小模块输出资产、边界、攻击路径和对应证据。
- 安装配方：S1；按固定源版本单项安装；此命令重新取得上游版本，不保证与本机历史副本完全相同。

```powershell
& "$ToolboxPython" "$SkillInstaller" --repo openai/skills --path skills/.curated/security-threat-model --ref 49f948faa9258a0c61caceaf225e179651397431 --name security-threat-model --dest "$SkillRoot"
```

#### codex-sentry · sentry

- 用途：只读查询 Sentry 错误与事件。
- 本机来源位置：`~/.codex/skills/sentry/SKILL.md`。
- 重装源：[openai/skills](https://github.com/openai/skills/tree/49f948faa9258a0c61caceaf225e179651397431/skills/.curated/sentry)，目录 `skills/.curated/sentry`；SKILL.md accessible；本地 SKILL.md 与本次上游版本一致。
- 来源证据：2026-09-18 GitHub 官方 curated 目录确认同名安装源；本机原安装记录缺失，是否同版另见哈希比对。
- 依赖：Sentry CLI；Sentry 本机登录 / 令牌和项目读取权限。
- Windows：文本工作流可迁移；所需运行时 / 服务重新配置；Windows 未实测。
- 验收：运行 CLI --help 和身份检查；只读查询一个授权项目。
- 安装配方：S1；按固定源版本单项安装；此命令重新取得上游版本，不保证与本机历史副本完全相同。

```powershell
& "$ToolboxPython" "$SkillInstaller" --repo openai/skills --path skills/.curated/sentry --ref 49f948faa9258a0c61caceaf225e179651397431 --name sentry --dest "$SkillRoot"
```

#### codex-vercel-deploy · vercel-deploy

- 用途：创建 Vercel 网站部署。
- 本机来源位置：`~/.codex/skills/vercel-deploy/SKILL.md`。
- 重装源：[openai/skills](https://github.com/openai/skills/tree/49f948faa9258a0c61caceaf225e179651397431/skills/.curated/vercel-deploy)，目录 `skills/.curated/vercel-deploy`；SKILL.md accessible；本地 SKILL.md 与本次上游版本一致。
- 来源证据：2026-09-18 GitHub 官方 curated 目录确认同名安装源；本机原安装记录缺失，是否同版另见哈希比对。
- 依赖：Node.js / npm；Vercel CLI；账户授权；备用 deploy.sh 需要 Bash。
- Windows：优先 Windows CLI；备用 .sh 脚本需 Git Bash / WSL；未实测。
- 验收：vercel whoami；只在要求时创建预览部署。
- 安装配方：S1；按固定源版本单项安装；此命令重新取得上游版本，不保证与本机历史副本完全相同。

```powershell
& "$ToolboxPython" "$SkillInstaller" --repo openai/skills --path skills/.curated/vercel-deploy --ref 49f948faa9258a0c61caceaf225e179651397431 --name vercel-deploy --dest "$SkillRoot"
```

#### codex-yeet · yeet

- 用途：按用户指令提交、推送并创建 GitHub PR。
- 本机来源位置：`~/.codex/skills/yeet/SKILL.md`。
- 重装源：[openai/skills](https://github.com/openai/skills/tree/49f948faa9258a0c61caceaf225e179651397431/skills/.curated/yeet)，目录 `skills/.curated/yeet`；SKILL.md accessible；本地 SKILL.md 与本次上游版本一致。
- 来源证据：2026-09-18 GitHub 官方 curated 目录确认同名安装源；本机原安装记录缺失，是否同版另见哈希比对。
- 依赖：Git；GitHub CLI；仓库写入权限；用户明确提交 / 推送授权。
- Windows：文本工作流可迁移；所需运行时 / 服务重新配置；Windows 未实测。
- 验收：gh auth status；git status；仅做只读准备检查，不用真实推送验收。
- 安装配方：S1；按固定源版本单项安装；此命令重新取得上游版本，不保证与本机历史副本完全相同。

```powershell
& "$ToolboxPython" "$SkillInstaller" --repo openai/skills --path skills/.curated/yeet --ref 49f948faa9258a0c61caceaf225e179651397431 --name yeet --dest "$SkillRoot"
```

#### agents-codebase-design · codebase-design

- 用途：分析模块边界和代码架构。
- 本机来源位置：`~/.agents/skills/codebase-design/SKILL.md`。
- 重装源：[mattpocock/skills](https://github.com/mattpocock/skills/tree/74ca5fe077456a0b3b2f5310cf9430999fd0b5fd/skills/engineering/codebase-design)，目录 `skills/engineering/codebase-design`；SKILL.md accessible；本地 SKILL.md 与本次上游版本不同。
- 来源证据：~/.agents/.skill-lock.json 记录 source/sourceUrl/skillPath；原安装时间 2026-07-29。
- 依赖：无额外必需 CLI；实时研究或实际项目运行时按任务需要提供。
- Windows：文本工作流可迁移；所需运行时 / 服务重新配置；Windows 未实测。
- 验收：对一个小模块识别边界和依赖。
- 安装配方：S1；按固定源版本单项安装；此命令重新取得上游版本，不保证与本机历史副本完全相同。

```powershell
& "$ToolboxPython" "$SkillInstaller" --repo mattpocock/skills --path skills/engineering/codebase-design --ref 74ca5fe077456a0b3b2f5310cf9430999fd0b5fd --name codebase-design --dest "$SkillRoot"
```

#### agents-domain-modeling · domain-modeling

- 用途：梳理业务概念和领域模型。
- 本机来源位置：`~/.agents/skills/domain-modeling/SKILL.md`。
- 重装源：[mattpocock/skills](https://github.com/mattpocock/skills/tree/74ca5fe077456a0b3b2f5310cf9430999fd0b5fd/skills/engineering/domain-modeling)，目录 `skills/engineering/domain-modeling`；SKILL.md accessible；本地 SKILL.md 与本次上游版本不同。
- 来源证据：~/.agents/.skill-lock.json 记录 source/sourceUrl/skillPath；原安装时间 2026-07-29。
- 依赖：无额外必需 CLI；实时研究或实际项目运行时按任务需要提供。
- Windows：文本工作流可迁移；所需运行时 / 服务重新配置；Windows 未实测。
- 验收：对一个示例业务形成术语和实体关系。
- 安装配方：S1；按固定源版本单项安装；此命令重新取得上游版本，不保证与本机历史副本完全相同。

```powershell
& "$ToolboxPython" "$SkillInstaller" --repo mattpocock/skills --path skills/engineering/domain-modeling --ref 74ca5fe077456a0b3b2f5310cf9430999fd0b5fd --name domain-modeling --dest "$SkillRoot"
```

#### agents-frontend-design · frontend-design

- 用途：设计并实现有明确视觉风格的页面。
- 本机来源位置：`~/.agents/skills/frontend-design/SKILL.md`。
- 重装源：[anthropics/skills](https://github.com/anthropics/skills/tree/34040c9c568585f6929bedeaad110ad08f079624/skills/frontend-design)，目录 `skills/frontend-design`；SKILL.md accessible；本地 SKILL.md 与本次上游版本不同。
- 来源证据：~/.agents/.skill-lock.json 记录 source/sourceUrl/skillPath；原安装时间 2026-07-29。
- 依赖：无额外必需 CLI；实时研究或实际项目运行时按任务需要提供。
- Windows：文本工作流可迁移；所需运行时 / 服务重新配置；Windows 未实测。
- 验收：渲染一个测试页面并检查键盘和窄屏。
- 安装配方：S1；按固定源版本单项安装；此命令重新取得上游版本，不保证与本机历史副本完全相同。

```powershell
& "$ToolboxPython" "$SkillInstaller" --repo anthropics/skills --path skills/frontend-design --ref 34040c9c568585f6929bedeaad110ad08f079624 --name frontend-design --dest "$SkillRoot"
```

#### agents-improve-codebase-architecture · improve-codebase-architecture

- 用途：评估并改进代码库架构。
- 本机来源位置：`~/.agents/skills/improve-codebase-architecture/SKILL.md`。
- 重装源：[mattpocock/skills](https://github.com/mattpocock/skills/tree/74ca5fe077456a0b3b2f5310cf9430999fd0b5fd/skills/engineering/improve-codebase-architecture)，目录 `skills/engineering/improve-codebase-architecture`；SKILL.md accessible；本地 SKILL.md 与本次上游版本不同。
- 来源证据：~/.agents/.skill-lock.json 记录 source/sourceUrl/skillPath；原安装时间 2026-07-29。
- 依赖：无额外必需 CLI；实时研究或实际项目运行时按任务需要提供。
- Windows：文本工作流可迁移；所需运行时 / 服务重新配置；Windows 未实测。
- 验收：只读检查一个模块，给出最小改进点。
- 取舍：磁盘中存在，但盘点会话的 Skills 列表未显式展示；按新机会话实际暴露判断。
- 安装配方：S1；按固定源版本单项安装；此命令重新取得上游版本，不保证与本机历史副本完全相同。

```powershell
& "$ToolboxPython" "$SkillInstaller" --repo mattpocock/skills --path skills/engineering/improve-codebase-architecture --ref 74ca5fe077456a0b3b2f5310cf9430999fd0b5fd --name improve-codebase-architecture --dest "$SkillRoot"
```

#### agents-python-resilience · python-resilience

- 用途：为 Python 外部调用加入合理重试与容错。
- 本机来源位置：`~/.agents/skills/python-resilience/SKILL.md`。
- 重装源：[wshobson/agents](https://github.com/wshobson/agents/tree/4236bb91f8395b0435f1d8b8baf9e8e4c69a8620/plugins/python-development/skills/python-resilience)，目录 `plugins/python-development/skills/python-resilience`；SKILL.md accessible；本地 SKILL.md 与本次上游版本一致。
- 来源证据：~/.agents/.skill-lock.json 记录 source/sourceUrl/skillPath；原安装时间 2026-07-29。
- 依赖：Python；项目实际选用的重试依赖。
- Windows：文本工作流可迁移；所需运行时 / 服务重新配置；Windows 未实测。
- 验收：运行项目现有超时 / 重试测试，确认失败可观察。
- 安装配方：S1；按固定源版本单项安装；此命令重新取得上游版本，不保证与本机历史副本完全相同。

```powershell
& "$ToolboxPython" "$SkillInstaller" --repo wshobson/agents --path plugins/python-development/skills/python-resilience --ref 4236bb91f8395b0435f1d8b8baf9e8e4c69a8620 --name python-resilience --dest "$SkillRoot"
```

#### agents-python-testing-patterns · python-testing-patterns

- 用途：设计 Python 测试与必要测试数据。
- 本机来源位置：`~/.agents/skills/python-testing-patterns/SKILL.md`。
- 重装源：[wshobson/agents](https://github.com/wshobson/agents/tree/4236bb91f8395b0435f1d8b8baf9e8e4c69a8620/plugins/python-development/skills/python-testing-patterns)，目录 `plugins/python-development/skills/python-testing-patterns`；SKILL.md accessible；本地 SKILL.md 与本次上游版本一致。
- 来源证据：~/.agents/.skill-lock.json 记录 source/sourceUrl/skillPath；原安装时间 2026-07-29。
- 依赖：Python；项目现有 pytest 等测试依赖。
- Windows：文本工作流可迁移；所需运行时 / 服务重新配置；Windows 未实测。
- 验收：运行一个与项目真实行为有关的小测试。
- 安装配方：S1；按固定源版本单项安装；此命令重新取得上游版本，不保证与本机历史副本完全相同。

```powershell
& "$ToolboxPython" "$SkillInstaller" --repo wshobson/agents --path plugins/python-development/skills/python-testing-patterns --ref 4236bb91f8395b0435f1d8b8baf9e8e4c69a8620 --name python-testing-patterns --dest "$SkillRoot"
```

#### agents-systematic-debugging · systematic-debugging

- 用途：追踪根因并验证修复。
- 本机来源位置：`~/.agents/skills/systematic-debugging/SKILL.md`。
- 重装源：[obra/superpowers](https://github.com/obra/superpowers/tree/b36e0829c6d0140e93cfef2ca599b1b07d4a7797/skills/systematic-debugging)，目录 `skills/systematic-debugging`；SKILL.md accessible；本地 SKILL.md 与本次上游版本一致。
- 来源证据：~/.agents/.skill-lock.json 记录 source/sourceUrl/skillPath；原安装时间 2026-07-29。
- 依赖：项目运行时和测试入口；find-polluter.sh 需 Bash。
- Windows：核心文本可迁移；附带 .sh 辅助脚本需 Git Bash / WSL；未实测。
- 验收：复现一个测试失败，定位根因并用原测试验证。
- 取舍：与 Superpowers 插件同名 Skill 重叠；已装插件时通常无需独立版。
- 安装配方：S1；按固定源版本单项安装；此命令重新取得上游版本，不保证与本机历史副本完全相同。

```powershell
& "$ToolboxPython" "$SkillInstaller" --repo obra/superpowers --path skills/systematic-debugging --ref b36e0829c6d0140e93cfef2ca599b1b07d4a7797 --name systematic-debugging --dest "$SkillRoot"
```

#### agents-ui-ux-pro-max · ui-ux-pro-max

- 用途：检索界面设计规范与设计方案。
- 本机来源位置：`~/.agents/skills/ui-ux-pro-max/SKILL.md`。
- 重装源：[nextlevelbuilder/ui-ux-pro-max-skill](https://github.com/nextlevelbuilder/ui-ux-pro-max-skill/tree/15de38fb70bc80ae9276fa7703b48ae861a672e6/.claude/skills/ui-ux-pro-max)，目录 `.claude/skills/ui-ux-pro-max`；SKILL.md accessible；本地 SKILL.md 与本次上游版本不同。
- 来源证据：~/.agents/.skill-lock.json 记录 source/sourceUrl/skillPath；原安装时间 2026-07-29。
- 依赖：Python（附带设计检索脚本）。
- Windows：文本工作流可迁移；所需运行时 / 服务重新配置；Windows 未实测。
- 验收：运行 scripts/search.py --help，并完成一次小型检索。
- 安装配方：S1；按固定源版本单项安装；此命令重新取得上游版本，不保证与本机历史副本完全相同。

```powershell
& "$ToolboxPython" "$SkillInstaller" --repo nextlevelbuilder/ui-ux-pro-max-skill --path .claude/skills/ui-ux-pro-max --ref 15de38fb70bc80ae9276fa7703b48ae861a672e6 --name ui-ux-pro-max --dest "$SkillRoot"
```

#### agents-web-design-guidelines · web-design-guidelines

- 用途：审查网页交互与可访问性规范。
- 本机来源位置：`~/.agents/skills/web-design-guidelines/SKILL.md`。
- 重装源：[vercel-labs/agent-skills](https://github.com/vercel-labs/agent-skills/tree/063bee94c3f4df8453406c830b0a7df0f2860278/skills/web-design-guidelines)，目录 `skills/web-design-guidelines`；SKILL.md accessible；本地 SKILL.md 与本次上游版本一致。
- 来源证据：~/.agents/.skill-lock.json 记录 source/sourceUrl/skillPath；原安装时间 2026-07-29。
- 依赖：联网读取最新规范；待审查前端源码。
- Windows：文本工作流可迁移；所需运行时 / 服务重新配置；Windows 未实测。
- 验收：检查一个页面组件，返回有位置证据的交互 / 可访问性发现。
- 安装配方：S1；按固定源版本单项安装；此命令重新取得上游版本，不保证与本机历史副本完全相同。

```powershell
& "$ToolboxPython" "$SkillInstaller" --repo vercel-labs/agent-skills --path skills/web-design-guidelines --ref 063bee94c3f4df8453406c830b0a7df0f2860278 --name web-design-guidelines --dest "$SkillRoot"
```

### 文档与视频（8）


#### codex-batch-video-remix · batch-video-remix

- 用途：按音轨与开头素材批量生成竖屏商品视频。
- 本机来源位置：`~/.codex/skills/batch-video-remix/SKILL.md`。
- 重装源：[custom/skills/batch-video-remix](../custom/skills/batch-video-remix)；任务记忆确认本机创建；本仓保存脱敏快照。
- 依赖：Python 3；FFmpeg / FFprobe；素材与可写输出目录。
- Windows：Python / FFmpeg 可移植；生成的 shell 启动片段需在 Windows 调整；未实测。
- 验收：运行随附 unittest；用少量素材产出 1 条视频并运行 verify。
- 安装配方：S2；使用本仓脱敏快照，先读 custom/README.md；目标已存在时停止，不覆盖。

```powershell
$dest = Join-Path $SkillRoot "batch-video-remix"; $legacy = Join-Path $env:USERPROFILE ".codex/skills/batch-video-remix"; if ((Test-Path -LiteralPath $dest) -or (Test-Path -LiteralPath $legacy)) { throw "目标或旧路径已存在，请先比较，不覆盖" }; Copy-Item -LiteralPath (Join-Path $ToolboxRoot "custom/skills/batch-video-remix") -Destination $dest -Recurse -ErrorAction Stop; if (-not (Test-Path -LiteralPath (Join-Path $dest "SKILL.md"))) { throw "复制未通过 SKILL.md 检查" }
```

#### codex-humanizer · humanizer

- 用途：改写文案，减少模板化与机械表达。
- 本机来源位置：`~/.codex/skills/humanizer/SKILL.md`。
- 重装源：[blader/humanizer](https://github.com/blader/humanizer/tree/9862685f575c65a8247f90369951df1b3416e3d6)，目录 `.`；SKILL.md accessible；本地 SKILL.md 与本次上游版本不同。
- 来源证据：本机 README 明确给出该仓库安装指令。
- 依赖：无额外必需 CLI / 服务。
- Windows：文本工作流可迁移；所需运行时 / 服务重新配置；Windows 未实测。
- 验收：改写一段测试文案，保留原有事实。
- 安装配方：S1；按固定源版本单项安装；此命令重新取得上游版本，不保证与本机历史副本完全相同。

```powershell
& "$ToolboxPython" "$SkillInstaller" --repo blader/humanizer --path . --ref 9862685f575c65a8247f90369951df1b3416e3d6 --name humanizer --dest "$SkillRoot"
```

#### codex-pdf · pdf

- 用途：读取、生成并检查 PDF 版式。
- 本机来源位置：`~/.codex/skills/pdf/SKILL.md`。
- 重装源：[openai/skills](https://github.com/openai/skills/tree/49f948faa9258a0c61caceaf225e179651397431/skills/.curated/pdf)，目录 `skills/.curated/pdf`；SKILL.md accessible；本地 SKILL.md 与本次上游版本一致。
- 来源证据：2026-09-18 GitHub 官方 curated 目录确认同名安装源；本机原安装记录缺失，是否同版另见哈希比对。
- 依赖：Python；reportlab / pdfplumber / pypdf；Poppler（渲染）。
- Windows：文本工作流可迁移；所需运行时 / 服务重新配置；Windows 未实测。
- 验收：生成一页测试 PDF 并渲染预览，检查字体和分页。
- 取舍：与 PDF 官方插件用途重叠；通常先选插件，独立版供自管 Python 工具链时选择。
- 安装配方：S1；按固定源版本单项安装；此命令重新取得上游版本，不保证与本机历史副本完全相同。

```powershell
& "$ToolboxPython" "$SkillInstaller" --repo openai/skills --path skills/.curated/pdf --ref 49f948faa9258a0c61caceaf225e179651397431 --name pdf --dest "$SkillRoot"
```

#### codex-remotion-video-skill · remotion-video

- 用途：用 React / Remotion 编程制作视频。
- 本机来源位置：`~/.codex/skills/remotion-video-skill/SKILL.md`。
- 重装源：[wshuyi/remotion-video-skill](https://github.com/wshuyi/remotion-video-skill/tree/d16ebd9ca330d636cf82bfd33d48ae12df74fadd)，目录 `.`；SKILL.md accessible；本地 SKILL.md 与本次上游版本一致。
- 来源证据：本机 README_CN.md 明确给出该仓库安装指令。
- 依赖：Node.js；Remotion / React 项目；FFmpeg；所选配音服务或 Python 包。
- Windows：文本工作流可迁移；所需运行时 / 服务重新配置；Windows 未实测。
- 验收：渲染 3 秒测试视频，确认帧数、画面和音频。
- 安装配方：S1；按固定源版本单项安装；此命令重新取得上游版本，不保证与本机历史副本完全相同。

```powershell
& "$ToolboxPython" "$SkillInstaller" --repo wshuyi/remotion-video-skill --path . --ref d16ebd9ca330d636cf82bfd33d48ae12df74fadd --name remotion-video-skill --dest "$SkillRoot"
```

#### codex-screenshot · screenshot

- 用途：截取桌面、窗口或局部画面。
- 本机来源位置：`~/.codex/skills/screenshot/SKILL.md`。
- 重装源：[openai/skills](https://github.com/openai/skills/tree/49f948faa9258a0c61caceaf225e179651397431/skills/.curated/screenshot)，目录 `skills/.curated/screenshot`；SKILL.md accessible；本地 SKILL.md 与本次上游版本一致。
- 来源证据：2026-09-18 GitHub 官方 curated 目录确认同名安装源；本机原安装记录缺失，是否同版另见哈希比对。
- 依赖：Windows PowerShell 截图脚本；桌面会话及系统截图权限。
- Windows：本机包含 take_screenshot.ps1；需 Windows 桌面实测。
- 验收：调用附带 take_screenshot.ps1，确认截图文件可打开。
- 安装配方：S1；按固定源版本单项安装；此命令重新取得上游版本，不保证与本机历史副本完全相同。

```powershell
& "$ToolboxPython" "$SkillInstaller" --repo openai/skills --path skills/.curated/screenshot --ref 49f948faa9258a0c61caceaf225e179651397431 --name screenshot --dest "$SkillRoot"
```

#### codex-speech · speech

- 用途：调用 OpenAI 语音 API 生成配音。
- 本机来源位置：`~/.codex/skills/speech/SKILL.md`。
- 重装源：[openai/skills](https://github.com/openai/skills/tree/49f948faa9258a0c61caceaf225e179651397431/skills/.curated/speech)，目录 `skills/.curated/speech`；SKILL.md accessible；本地 SKILL.md 与本次上游版本一致。
- 来源证据：2026-09-18 GitHub 官方 curated 目录确认同名安装源；本机原安装记录缺失，是否同版另见哈希比对。
- 依赖：Python；openai Python 包；本机 OPENAI_API_KEY；API 账户配额。
- Windows：Python 工作流可迁移；需重新配置 API 授权；未做 Windows 实测。
- 验收：先运行附带 CLI --help；需要真实验收时合成短句并试听。
- 安装配方：S1；按固定源版本单项安装；此命令重新取得上游版本，不保证与本机历史副本完全相同。

```powershell
& "$ToolboxPython" "$SkillInstaller" --repo openai/skills --path skills/.curated/speech --ref 49f948faa9258a0c61caceaf225e179651397431 --name speech --dest "$SkillRoot"
```

#### codex-transcribe · transcribe

- 用途：音视频转写与说话人区分。
- 本机来源位置：`~/.codex/skills/transcribe/SKILL.md`。
- 重装源：[openai/skills](https://github.com/openai/skills/tree/49f948faa9258a0c61caceaf225e179651397431/skills/.curated/transcribe)，目录 `skills/.curated/transcribe`；SKILL.md accessible；本地 SKILL.md 与本次上游版本一致。
- 来源证据：2026-09-18 GitHub 官方 curated 目录确认同名安装源；本机原安装记录缺失，是否同版另见哈希比对。
- 依赖：Python；openai Python 包；本机 OPENAI_API_KEY；API 账户配额。
- Windows：Python 工作流可迁移；需重新配置 API 授权；未做 Windows 实测。
- 验收：先运行附带 CLI --help；需要真实验收时转写一小段测试音频。
- 安装配方：S1；按固定源版本单项安装；此命令重新取得上游版本，不保证与本机历史副本完全相同。

```powershell
& "$ToolboxPython" "$SkillInstaller" --repo openai/skills --path skills/.curated/transcribe --ref 49f948faa9258a0c61caceaf225e179651397431 --name transcribe --dest "$SkillRoot"
```

#### agents-remotion-best-practices · remotion-best-practices

- 用途：按任务路由 Remotion 视频实现规范。
- 本机来源位置：`~/.agents/skills/remotion-best-practices/SKILL.md`。
- 重装源：[remotion-dev/skills](https://github.com/remotion-dev/skills/tree/bbb139d5ba3709b1ffeb27184e9579c681230a08/skills/remotion-best-practices)，目录 `skills/remotion-best-practices`；SKILL.md accessible；本地 SKILL.md 与本次上游版本不同。
- 来源证据：~/.agents/.skill-lock.json 记录 source/sourceUrl/skillPath；原安装时间 2026-07-29。
- 依赖：Node.js；Remotion；实际选择的媒体 / 地图组件。
- Windows：文本工作流可迁移；所需运行时 / 服务重新配置；Windows 未实测。
- 验收：对已有 Remotion 项目找到对应规则并渲染短片段。
- 安装配方：S1；按固定源版本单项安装；此命令重新取得上游版本，不保证与本机历史副本完全相同。

```powershell
& "$ToolboxPython" "$SkillInstaller" --repo remotion-dev/skills --path skills/remotion-best-practices --ref bbb139d5ba3709b1ffeb27184e9579c681230a08 --name remotion-best-practices --dest "$SkillRoot"
```

### 业务与研究（11）


#### codex-agent-browser · agent-browser

- 用途：浏览器导航、填表、截图与页面验收。
- 本机来源位置：`~/.codex/skills/agent-browser/SKILL.md`。
- 重装源：[vercel-labs/agent-browser](https://github.com/vercel-labs/agent-browser/tree/aff6125c023b810ea3f2e5deec5379e9a4270bdc/skills/agent-browser)，目录 `skills/agent-browser`；SKILL.md accessible；本地 SKILL.md 与本次上游版本不同。
- 来源证据：任务记忆记录官方安装；2026-09-18 核对上游文件。
- 依赖：Node.js / npm；agent-browser CLI；其管理的 Chromium。
- Windows：需要 Windows 版 CLI / 浏览器重新安装；未做 Windows 实测。
- 验收：agent-browser --version；打开 example.com，读标题后关闭。
- 安装配方：S1；按固定源版本单项安装；此命令重新取得上游版本，不保证与本机历史副本完全相同。

```powershell
& "$ToolboxPython" "$SkillInstaller" --repo vercel-labs/agent-browser --path skills/agent-browser --ref aff6125c023b810ea3f2e5deec5379e9a4270bdc --name agent-browser --dest "$SkillRoot"
```

#### codex-cross-border-ecommerce · cross-border-ecommerce

- 用途：评估跨境电商市场、履约与进入策略。
- 本机来源位置：`~/.codex/skills/cross-border-ecommerce/SKILL.md`。
- 重装源：[nexscope-ai/eCommerce-Skills](https://github.com/nexscope-ai/eCommerce-Skills/tree/ee0fb29433d02ccc22e3e6cea9ab4586d49fd42e/cross-border-ecommerce)，目录 `cross-border-ecommerce`；SKILL.md accessible；本地 SKILL.md 与本次上游版本一致。
- 来源证据：任务记忆记录来源；SKILL.md 链接同仓库。
- 依赖：联网核对市场与税费资料；无内置必需 API Key。
- Windows：文本工作流可迁移；所需运行时 / 服务重新配置；Windows 未实测。
- 验收：输出一个目标市场评估，当前税费与法规有新近来源。
- 安装配方：S1；按固定源版本单项安装；此命令重新取得上游版本，不保证与本机历史副本完全相同。

```powershell
& "$ToolboxPython" "$SkillInstaller" --repo nexscope-ai/eCommerce-Skills --path cross-border-ecommerce --ref ee0fb29433d02ccc22e3e6cea9ab4586d49fd42e --name cross-border-ecommerce --dest "$SkillRoot"
```

#### codex-deploy-proxy-network · deploy-proxy-network

- 用途：规划和交付电商代理网络。
- 本机来源位置：`~/.codex/skills/deploy-proxy-network/SKILL.md`。
- 重装源：[custom/skills/deploy-proxy-network](../custom/skills/deploy-proxy-network)；本机副本经脱敏归档；原始 Skill 来源或改写范围见 custom/README.md。
- 依赖：SSH 客户端；授权服务器；具体网络组件按方案选装。
- Windows：客户端可迁移；服务器脚本仍在目标 Linux 执行；未做 Windows 实测。
- 验收：先生成脱敏方案；实际连接与出口检查在授权测试服务器上执行。
- 安装配方：S2；使用本仓脱敏快照，先读 custom/README.md；目标已存在时停止，不覆盖。

```powershell
$dest = Join-Path $SkillRoot "deploy-proxy-network"; $legacy = Join-Path $env:USERPROFILE ".codex/skills/deploy-proxy-network"; if ((Test-Path -LiteralPath $dest) -or (Test-Path -LiteralPath $legacy)) { throw "目标或旧路径已存在，请先比较，不覆盖" }; Copy-Item -LiteralPath (Join-Path $ToolboxRoot "custom/skills/deploy-proxy-network") -Destination $dest -Recurse -ErrorAction Stop; if (-not (Test-Path -LiteralPath (Join-Path $dest "SKILL.md"))) { throw "复制未通过 SKILL.md 检查" }
```

#### codex-linear · linear

- 用途：管理 Linear 事项与项目。
- 本机来源位置：`~/.codex/skills/linear/SKILL.md`。
- 重装源：[openai/skills](https://github.com/openai/skills/tree/49f948faa9258a0c61caceaf225e179651397431/skills/.curated/linear)，目录 `skills/.curated/linear`；SKILL.md accessible；本地 SKILL.md 与本次上游版本一致。
- 来源证据：2026-09-18 GitHub 官方 curated 目录确认同名安装源；本机原安装记录缺失，是否同版另见哈希比对。
- 依赖：Linear MCP / App；新机确认账户授权和项目权限。
- Windows：文本工作流可迁移；所需运行时 / 服务重新配置；Windows 未实测。
- 验收：只读列出一个已授权项目或指定 issue。
- 安装配方：S1；按固定源版本单项安装；此命令重新取得上游版本，不保证与本机历史副本完全相同。

```powershell
& "$ToolboxPython" "$SkillInstaller" --repo openai/skills --path skills/.curated/linear --ref 49f948faa9258a0c61caceaf225e179651397431 --name linear --dest "$SkillRoot"
```

#### codex-mediacrawler · mediacrawler

- 用途：使用 MediaCrawler 获取公开平台内容。
- 本机来源位置：`~/.codex/skills/mediacrawler/SKILL.md`。
- 重装源：[custom/skills/mediacrawler](../custom/skills/mediacrawler)；本机副本经脱敏归档；原始 Skill 来源或改写范围见 custom/README.md。
- 依赖：MediaCrawler 源码与其依赖；uv / Python；浏览器；平台登录按需配置。
- Windows：重新创建 Windows Python / 浏览器环境；不复制 Mac venv 或登录态；未实测。
- 验收：先运行所装版本的 --help；在允许的测试内容上做最小抓取。
- 安装配方：S2；使用本仓脱敏快照，先读 custom/README.md；目标已存在时停止，不覆盖。

```powershell
$dest = Join-Path $SkillRoot "mediacrawler"; $legacy = Join-Path $env:USERPROFILE ".codex/skills/mediacrawler"; if ((Test-Path -LiteralPath $dest) -or (Test-Path -LiteralPath $legacy)) { throw "目标或旧路径已存在，请先比较，不覆盖" }; Copy-Item -LiteralPath (Join-Path $ToolboxRoot "custom/skills/mediacrawler") -Destination $dest -Recurse -ErrorAction Stop; if (-not (Test-Path -LiteralPath (Join-Path $dest "SKILL.md"))) { throw "复制未通过 SKILL.md 检查" }
```

#### codex-notion-research-documentation · notion-research-documentation

- 用途：检索 Notion 内容并生成带来源文档。
- 本机来源位置：`~/.codex/skills/notion-research-documentation/SKILL.md`。
- 重装源：[openai/skills](https://github.com/openai/skills/tree/49f948faa9258a0c61caceaf225e179651397431/skills/.curated/notion-research-documentation)，目录 `skills/.curated/notion-research-documentation`；SKILL.md accessible；本地 SKILL.md 与本次上游版本一致。
- 来源证据：2026-09-18 GitHub 官方 curated 目录确认同名安装源；本机原安装记录缺失，是否同版另见哈希比对。
- 依赖：Notion MCP / App；目标 workspace 和页面权限。
- Windows：文本工作流可迁移；所需运行时 / 服务重新配置；Windows 未实测。
- 验收：只读检索一篇可访问页面并返回引用链接。
- 安装配方：S1；按固定源版本单项安装；此命令重新取得上游版本，不保证与本机历史副本完全相同。

```powershell
& "$ToolboxPython" "$SkillInstaller" --repo openai/skills --path skills/.curated/notion-research-documentation --ref 49f948faa9258a0c61caceaf225e179651397431 --name notion-research-documentation --dest "$SkillRoot"
```

#### codex-seo-audit · seo-audit

- 用途：审查网站技术与内容 SEO。
- 本机来源位置：`~/.codex/skills/seo-audit/SKILL.md`。
- 重装源：[coreyhaines31/marketingskills](https://github.com/coreyhaines31/marketingskills/tree/5b2c0007766c6a1cf1d53fd8fc73e979e0821022/skills/seo-audit)，目录 `skills/seo-audit`；SKILL.md accessible；本地 SKILL.md 与本次上游版本一致。
- 来源证据：任务记忆记录来源；本机 frontmatter 版本 2.0.1。
- 依赖：网页读取或浏览器；网站地址；需要时再授权分析平台。
- Windows：文本工作流可迁移；所需运行时 / 服务重新配置；Windows 未实测。
- 验收：读取目标测试页面并列出可复核的 SEO 发现。
- 安装配方：S1；按固定源版本单项安装；此命令重新取得上游版本，不保证与本机历史副本完全相同。

```powershell
& "$ToolboxPython" "$SkillInstaller" --repo coreyhaines31/marketingskills --path skills/seo-audit --ref 5b2c0007766c6a1cf1d53fd8fc73e979e0821022 --name seo-audit --dest "$SkillRoot"
```

#### agents-ad-creative · ad-creative

- 用途：生成和迭代广告创意文案。
- 本机来源位置：`~/.agents/skills/ad-creative/SKILL.md`。
- 重装源：[coreyhaines31/marketingskills](https://github.com/coreyhaines31/marketingskills/tree/5b2c0007766c6a1cf1d53fd8fc73e979e0821022/skills/ad-creative)，目录 `skills/ad-creative`；SKILL.md accessible；本地 SKILL.md 与本次上游版本不同。
- 来源证据：~/.agents/.skill-lock.json 记录 source/sourceUrl/skillPath；原安装时间 2026-07-29。
- 依赖：无额外必需 CLI；实时研究或实际项目运行时按任务需要提供。
- Windows：文本工作流可迁移；所需运行时 / 服务重新配置；Windows 未实测。
- 验收：用虚构产品生成 3 条广告，不自动发布。
- 安装配方：S1；按固定源版本单项安装；此命令重新取得上游版本，不保证与本机历史副本完全相同。

```powershell
& "$ToolboxPython" "$SkillInstaller" --repo coreyhaines31/marketingskills --path skills/ad-creative --ref 5b2c0007766c6a1cf1d53fd8fc73e979e0821022 --name ad-creative --dest "$SkillRoot"
```

#### agents-agent-reach · agent-reach

- 用途：选择并探活互联网搜索与平台读取后端。
- 本机来源位置：`~/.agents/skills/agent-reach/SKILL.md`。
- 重装源：[Panniantong/Agent-Reach](https://github.com/Panniantong/Agent-Reach/tree/a19a171fa980a0785849596492e0af4db800c82f/agent_reach/skill)，目录 `agent_reach/skill`；SKILL.md accessible；本地 SKILL.md 与本次上游版本不同。
- 来源证据：本机 SKILL.md 指向该仓库；当前项目自带 Skill。
- 依赖：Python；Agent Reach CLI；各渠道 CLI / MCP 和授权按需安装。
- Windows：各渠道平台支持不同；以 Windows doctor 和实际读操作为准，未实测。
- 验收：agent-reach doctor；再对准备使用的单一渠道做最小读操作。
- 安装配方：S1；按固定源版本单项安装；此命令重新取得上游版本，不保证与本机历史副本完全相同。

```powershell
& "$ToolboxPython" "$SkillInstaller" --repo Panniantong/Agent-Reach --path agent_reach/skill --ref a19a171fa980a0785849596492e0af4db800c82f --name agent-reach --dest "$SkillRoot"
```

#### agents-backtesting-frameworks · backtesting-frameworks

- 用途：设计避免前视偏差的交易回测。
- 本机来源位置：`~/.agents/skills/backtesting-frameworks/SKILL.md`。
- 重装源：[wshobson/agents](https://github.com/wshobson/agents/tree/4236bb91f8395b0435f1d8b8baf9e8e4c69a8620/plugins/quantitative-trading/skills/backtesting-frameworks)，目录 `plugins/quantitative-trading/skills/backtesting-frameworks`；SKILL.md accessible；本地 SKILL.md 与本次上游版本一致。
- 来源证据：~/.agents/.skill-lock.json 记录 source/sourceUrl/skillPath；原安装时间 2026-07-29。
- 依赖：Python；数据源与项目所选科学计算依赖。
- Windows：文本工作流可迁移；所需运行时 / 服务重新配置；Windows 未实测。
- 验收：用小型固定数据运行一次回测，检查时间切分与前视偏差。
- 安装配方：S1；按固定源版本单项安装；此命令重新取得上游版本，不保证与本机历史副本完全相同。

```powershell
& "$ToolboxPython" "$SkillInstaller" --repo wshobson/agents --path plugins/quantitative-trading/skills/backtesting-frameworks --ref 4236bb91f8395b0435f1d8b8baf9e8e4c69a8620 --name backtesting-frameworks --dest "$SkillRoot"
```

#### agents-influencer-marketing · influencer-marketing

- 用途：设计达人合作与效果评估流程。
- 本机来源位置：`~/.agents/skills/influencer-marketing/SKILL.md`。
- 重装源：[coreyhaines31/marketingskills](https://github.com/coreyhaines31/marketingskills/tree/5b2c0007766c6a1cf1d53fd8fc73e979e0821022/skills/influencer-marketing)，目录 `skills/influencer-marketing`；SKILL.md accessible；本地 SKILL.md 与本次上游版本不同。
- 来源证据：~/.agents/.skill-lock.json 记录 source/sourceUrl/skillPath；原安装时间 2026-07-29。
- 依赖：无额外必需 CLI；实时研究或实际项目运行时按任务需要提供。
- Windows：文本工作流可迁移；所需运行时 / 服务重新配置；Windows 未实测。
- 验收：用虚构产品给出达人筛选条件和合作验收方式。
- 安装配方：S1；按固定源版本单项安装；此命令重新取得上游版本，不保证与本机历史副本完全相同。

```powershell
& "$ToolboxPython" "$SkillInstaller" --repo coreyhaines31/marketingskills --path skills/influencer-marketing --ref 5b2c0007766c6a1cf1d53fd8fc73e979e0821022 --name influencer-marketing --dest "$SkillRoot"
```

### 飞书（27）


#### agents-lark-approval · lark-approval

- 用途：查询和处理本人飞书审批。
- 本机来源位置：`~/.agents/skills/lark-approval/SKILL.md`。
- 重装源：[larksuite/cli](https://github.com/larksuite/cli/tree/1da5768f96ed22e774a09fa2aa60af607d63a99e/skills/lark-approval)，目录 `skills/lark-approval`；SKILL.md accessible；本地 SKILL.md 与本次上游版本不同。
- 来源证据：~/.agents/.skill-lock.json 记录 source/sourceUrl/skillPath；原安装时间 2026-06-23。
- 依赖：lark-cli；新机重新登录；对应飞书 API scope / 资源权限。
- Windows：文本工作流可迁移；所需运行时 / 服务重新配置；Windows 未实测。
- 验收：先运行 lark-cli --help；按 Skill 做一次最小只读查询，缺少 scope 时明确报错，不发送消息或改动业务数据。
- 安装配方：S1；按固定源版本单项安装；此命令重新取得上游版本，不保证与本机历史副本完全相同。

```powershell
& "$ToolboxPython" "$SkillInstaller" --repo larksuite/cli --path skills/lark-approval --ref 1da5768f96ed22e774a09fa2aa60af607d63a99e --name lark-approval --dest "$SkillRoot"
```

#### agents-lark-apps · lark-apps

- 用途：创建和托管妙搭应用。
- 本机来源位置：`~/.agents/skills/lark-apps/SKILL.md`。
- 重装源：[larksuite/cli](https://github.com/larksuite/cli/tree/1da5768f96ed22e774a09fa2aa60af607d63a99e/skills/lark-apps)，目录 `skills/lark-apps`；SKILL.md accessible；本地 SKILL.md 与本次上游版本不同。
- 来源证据：~/.agents/.skill-lock.json 记录 source/sourceUrl/skillPath；原安装时间 2026-06-23。
- 依赖：lark-cli；新机重新登录；对应飞书 API scope / 资源权限；所选应用的 Node.js / 其他运行时。
- Windows：文本工作流可迁移；所需运行时 / 服务重新配置；Windows 未实测。
- 验收：先运行 lark-cli --help；按 Skill 做一次最小只读查询，缺少 scope 时明确报错，不发送消息或改动业务数据。
- 安装配方：S1；按固定源版本单项安装；此命令重新取得上游版本，不保证与本机历史副本完全相同。

```powershell
& "$ToolboxPython" "$SkillInstaller" --repo larksuite/cli --path skills/lark-apps --ref 1da5768f96ed22e774a09fa2aa60af607d63a99e --name lark-apps --dest "$SkillRoot"
```

#### agents-lark-attendance · lark-attendance

- 用途：查询本人考勤记录。
- 本机来源位置：`~/.agents/skills/lark-attendance/SKILL.md`。
- 重装源：[larksuite/cli](https://github.com/larksuite/cli/tree/1da5768f96ed22e774a09fa2aa60af607d63a99e/skills/lark-attendance)，目录 `skills/lark-attendance`；SKILL.md accessible；本地 SKILL.md 与本次上游版本一致。
- 来源证据：~/.agents/.skill-lock.json 记录 source/sourceUrl/skillPath；原安装时间 2026-06-23。
- 依赖：lark-cli；新机重新登录；对应飞书 API scope / 资源权限。
- Windows：文本工作流可迁移；所需运行时 / 服务重新配置；Windows 未实测。
- 验收：先运行 lark-cli --help；按 Skill 做一次最小只读查询，缺少 scope 时明确报错，不发送消息或改动业务数据。
- 安装配方：S1；按固定源版本单项安装；此命令重新取得上游版本，不保证与本机历史副本完全相同。

```powershell
& "$ToolboxPython" "$SkillInstaller" --repo larksuite/cli --path skills/lark-attendance --ref 1da5768f96ed22e774a09fa2aa60af607d63a99e --name lark-attendance --dest "$SkillRoot"
```

#### agents-lark-base · lark-base

- 用途：管理多维表格字段、记录、视图和流程。
- 本机来源位置：`~/.agents/skills/lark-base/SKILL.md`。
- 重装源：[larksuite/cli](https://github.com/larksuite/cli/tree/1da5768f96ed22e774a09fa2aa60af607d63a99e/skills/lark-base)，目录 `skills/lark-base`；SKILL.md accessible；本地 SKILL.md 与本次上游版本不同。
- 来源证据：~/.agents/.skill-lock.json 记录 source/sourceUrl/skillPath；原安装时间 2026-06-23。
- 依赖：lark-cli；新机重新登录；对应飞书 API scope / 资源权限。
- Windows：文本工作流可迁移；所需运行时 / 服务重新配置；Windows 未实测。
- 验收：先运行 lark-cli --help；按 Skill 做一次最小只读查询，缺少 scope 时明确报错，不发送消息或改动业务数据。
- 安装配方：S1；按固定源版本单项安装；此命令重新取得上游版本，不保证与本机历史副本完全相同。

```powershell
& "$ToolboxPython" "$SkillInstaller" --repo larksuite/cli --path skills/lark-base --ref 1da5768f96ed22e774a09fa2aa60af607d63a99e --name lark-base --dest "$SkillRoot"
```

#### agents-lark-calendar · lark-calendar

- 用途：管理日程、忙闲与会议室。
- 本机来源位置：`~/.agents/skills/lark-calendar/SKILL.md`。
- 重装源：[larksuite/cli](https://github.com/larksuite/cli/tree/1da5768f96ed22e774a09fa2aa60af607d63a99e/skills/lark-calendar)，目录 `skills/lark-calendar`；SKILL.md accessible；本地 SKILL.md 与本次上游版本不同。
- 来源证据：~/.agents/.skill-lock.json 记录 source/sourceUrl/skillPath；原安装时间 2026-06-23。
- 依赖：lark-cli；新机重新登录；对应飞书 API scope / 资源权限。
- Windows：文本工作流可迁移；所需运行时 / 服务重新配置；Windows 未实测。
- 验收：先运行 lark-cli --help；按 Skill 做一次最小只读查询，缺少 scope 时明确报错，不发送消息或改动业务数据。
- 安装配方：S1；按固定源版本单项安装；此命令重新取得上游版本，不保证与本机历史副本完全相同。

```powershell
& "$ToolboxPython" "$SkillInstaller" --repo larksuite/cli --path skills/lark-calendar --ref 1da5768f96ed22e774a09fa2aa60af607d63a99e --name lark-calendar --dest "$SkillRoot"
```

#### agents-lark-contact · lark-contact

- 用途：按姓名或邮箱解析飞书通讯录成员。
- 本机来源位置：`~/.agents/skills/lark-contact/SKILL.md`。
- 重装源：[larksuite/cli](https://github.com/larksuite/cli/tree/1da5768f96ed22e774a09fa2aa60af607d63a99e/skills/lark-contact)，目录 `skills/lark-contact`；SKILL.md accessible；本地 SKILL.md 与本次上游版本不同。
- 来源证据：~/.agents/.skill-lock.json 记录 source/sourceUrl/skillPath；原安装时间 2026-06-23。
- 依赖：lark-cli；新机重新登录；对应飞书 API scope / 资源权限。
- Windows：文本工作流可迁移；所需运行时 / 服务重新配置；Windows 未实测。
- 验收：先运行 lark-cli --help；按 Skill 做一次最小只读查询，缺少 scope 时明确报错，不发送消息或改动业务数据。
- 安装配方：S1；按固定源版本单项安装；此命令重新取得上游版本，不保证与本机历史副本完全相同。

```powershell
& "$ToolboxPython" "$SkillInstaller" --repo larksuite/cli --path skills/lark-contact --ref 1da5768f96ed22e774a09fa2aa60af607d63a99e --name lark-contact --dest "$SkillRoot"
```

#### agents-lark-doc · lark-doc

- 用途：读取和编辑飞书云文档。
- 本机来源位置：`~/.agents/skills/lark-doc/SKILL.md`。
- 重装源：[larksuite/cli](https://github.com/larksuite/cli/tree/1da5768f96ed22e774a09fa2aa60af607d63a99e/skills/lark-doc)，目录 `skills/lark-doc`；SKILL.md accessible；本地 SKILL.md 与本次上游版本不同。
- 来源证据：~/.agents/.skill-lock.json 记录 source/sourceUrl/skillPath；原安装时间 2026-06-23。
- 依赖：lark-cli；新机重新登录；对应飞书 API scope / 资源权限。
- Windows：文本工作流可迁移；所需运行时 / 服务重新配置；Windows 未实测。
- 验收：先运行 lark-cli --help；按 Skill 做一次最小只读查询，缺少 scope 时明确报错，不发送消息或改动业务数据。
- 安装配方：S1；按固定源版本单项安装；此命令重新取得上游版本，不保证与本机历史副本完全相同。

```powershell
& "$ToolboxPython" "$SkillInstaller" --repo larksuite/cli --path skills/lark-doc --ref 1da5768f96ed22e774a09fa2aa60af607d63a99e --name lark-doc --dest "$SkillRoot"
```

#### agents-lark-drive · lark-drive

- 用途：管理飞书云盘文件和目录。
- 本机来源位置：`~/.agents/skills/lark-drive/SKILL.md`。
- 重装源：[larksuite/cli](https://github.com/larksuite/cli/tree/1da5768f96ed22e774a09fa2aa60af607d63a99e/skills/lark-drive)，目录 `skills/lark-drive`；SKILL.md accessible；本地 SKILL.md 与本次上游版本不同。
- 来源证据：~/.agents/.skill-lock.json 记录 source/sourceUrl/skillPath；原安装时间 2026-06-23。
- 依赖：lark-cli；新机重新登录；对应飞书 API scope / 资源权限。
- Windows：文本工作流可迁移；所需运行时 / 服务重新配置；Windows 未实测。
- 验收：先运行 lark-cli --help；按 Skill 做一次最小只读查询，缺少 scope 时明确报错，不发送消息或改动业务数据。
- 安装配方：S1；按固定源版本单项安装；此命令重新取得上游版本，不保证与本机历史副本完全相同。

```powershell
& "$ToolboxPython" "$SkillInstaller" --repo larksuite/cli --path skills/lark-drive --ref 1da5768f96ed22e774a09fa2aa60af607d63a99e --name lark-drive --dest "$SkillRoot"
```

#### agents-lark-event · lark-event

- 用途：监听和消费飞书实时事件。
- 本机来源位置：`~/.agents/skills/lark-event/SKILL.md`。
- 重装源：[larksuite/cli](https://github.com/larksuite/cli/tree/1da5768f96ed22e774a09fa2aa60af607d63a99e/skills/lark-event)，目录 `skills/lark-event`；SKILL.md accessible；本地 SKILL.md 与本次上游版本不同。
- 来源证据：~/.agents/.skill-lock.json 记录 source/sourceUrl/skillPath；原安装时间 2026-06-23。
- 依赖：lark-cli；新机重新登录；对应飞书 API scope / 资源权限；事件 / 会议应用能力须现场确认。
- Windows：文本工作流可迁移；所需运行时 / 服务重新配置；Windows 未实测。
- 验收：确认订阅配置后监听测试事件，验证事件可读并可停止。
- 安装配方：S1；按固定源版本单项安装；此命令重新取得上游版本，不保证与本机历史副本完全相同。

```powershell
& "$ToolboxPython" "$SkillInstaller" --repo larksuite/cli --path skills/lark-event --ref 1da5768f96ed22e774a09fa2aa60af607d63a99e --name lark-event --dest "$SkillRoot"
```

#### agents-lark-im · lark-im

- 用途：读取或按指令发送飞书消息并管理群聊。
- 本机来源位置：`~/.agents/skills/lark-im/SKILL.md`。
- 重装源：[larksuite/cli](https://github.com/larksuite/cli/tree/1da5768f96ed22e774a09fa2aa60af607d63a99e/skills/lark-im)，目录 `skills/lark-im`；SKILL.md accessible；本地 SKILL.md 与本次上游版本不同。
- 来源证据：~/.agents/.skill-lock.json 记录 source/sourceUrl/skillPath；原安装时间 2026-06-23。
- 依赖：lark-cli；新机重新登录；对应飞书 API scope / 资源权限。
- Windows：文本工作流可迁移；所需运行时 / 服务重新配置；Windows 未实测。
- 验收：先运行 lark-cli --help；按 Skill 做一次最小只读查询，缺少 scope 时明确报错，不发送消息或改动业务数据。
- 安装配方：S1；按固定源版本单项安装；此命令重新取得上游版本，不保证与本机历史副本完全相同。

```powershell
& "$ToolboxPython" "$SkillInstaller" --repo larksuite/cli --path skills/lark-im --ref 1da5768f96ed22e774a09fa2aa60af607d63a99e --name lark-im --dest "$SkillRoot"
```

#### agents-lark-mail · lark-mail

- 用途：查询、起草和按指令发送飞书邮件。
- 本机来源位置：`~/.agents/skills/lark-mail/SKILL.md`。
- 重装源：[larksuite/cli](https://github.com/larksuite/cli/tree/1da5768f96ed22e774a09fa2aa60af607d63a99e/skills/lark-mail)，目录 `skills/lark-mail`；SKILL.md accessible；本地 SKILL.md 与本次上游版本不同。
- 来源证据：~/.agents/.skill-lock.json 记录 source/sourceUrl/skillPath；原安装时间 2026-06-23。
- 依赖：lark-cli；新机重新登录；对应飞书 API scope / 资源权限。
- Windows：文本工作流可迁移；所需运行时 / 服务重新配置；Windows 未实测。
- 验收：先运行 lark-cli --help；按 Skill 做一次最小只读查询，缺少 scope 时明确报错，不发送消息或改动业务数据。
- 安装配方：S1；按固定源版本单项安装；此命令重新取得上游版本，不保证与本机历史副本完全相同。

```powershell
& "$ToolboxPython" "$SkillInstaller" --repo larksuite/cli --path skills/lark-mail --ref 1da5768f96ed22e774a09fa2aa60af607d63a99e --name lark-mail --dest "$SkillRoot"
```

#### agents-lark-markdown · lark-markdown

- 用途：管理飞书 Markdown 文件。
- 本机来源位置：`~/.agents/skills/lark-markdown/SKILL.md`。
- 重装源：[larksuite/cli](https://github.com/larksuite/cli/tree/1da5768f96ed22e774a09fa2aa60af607d63a99e/skills/lark-markdown)，目录 `skills/lark-markdown`；SKILL.md accessible；本地 SKILL.md 与本次上游版本不同。
- 来源证据：~/.agents/.skill-lock.json 记录 source/sourceUrl/skillPath；原安装时间 2026-06-23。
- 依赖：lark-cli；新机重新登录；对应飞书 API scope / 资源权限。
- Windows：文本工作流可迁移；所需运行时 / 服务重新配置；Windows 未实测。
- 验收：先运行 lark-cli --help；按 Skill 做一次最小只读查询，缺少 scope 时明确报错，不发送消息或改动业务数据。
- 安装配方：S1；按固定源版本单项安装；此命令重新取得上游版本，不保证与本机历史副本完全相同。

```powershell
& "$ToolboxPython" "$SkillInstaller" --repo larksuite/cli --path skills/lark-markdown --ref 1da5768f96ed22e774a09fa2aa60af607d63a99e --name lark-markdown --dest "$SkillRoot"
```

#### agents-lark-minutes · lark-minutes

- 用途：检索与处理飞书妙记。
- 本机来源位置：`~/.agents/skills/lark-minutes/SKILL.md`。
- 重装源：[larksuite/cli](https://github.com/larksuite/cli/tree/1da5768f96ed22e774a09fa2aa60af607d63a99e/skills/lark-minutes)，目录 `skills/lark-minutes`；SKILL.md accessible；本地 SKILL.md 与本次上游版本不同。
- 来源证据：~/.agents/.skill-lock.json 记录 source/sourceUrl/skillPath；原安装时间 2026-06-23。
- 依赖：lark-cli；新机重新登录；对应飞书 API scope / 资源权限。
- Windows：文本工作流可迁移；所需运行时 / 服务重新配置；Windows 未实测。
- 验收：先运行 lark-cli --help；按 Skill 做一次最小只读查询，缺少 scope 时明确报错，不发送消息或改动业务数据。
- 安装配方：S1；按固定源版本单项安装；此命令重新取得上游版本，不保证与本机历史副本完全相同。

```powershell
& "$ToolboxPython" "$SkillInstaller" --repo larksuite/cli --path skills/lark-minutes --ref 1da5768f96ed22e774a09fa2aa60af607d63a99e --name lark-minutes --dest "$SkillRoot"
```

#### agents-lark-note · lark-note

- 用途：按 ID 读取会议纪要详情。
- 本机来源位置：`~/.agents/skills/lark-note/SKILL.md`。
- 重装源：[larksuite/cli](https://github.com/larksuite/cli/tree/1da5768f96ed22e774a09fa2aa60af607d63a99e/skills/lark-note)，目录 `skills/lark-note`；SKILL.md accessible；本地 SKILL.md 与本次上游版本不同。
- 来源证据：~/.agents/.skill-lock.json 记录 source/sourceUrl/skillPath；原安装时间 2026-06-23。
- 依赖：lark-cli；新机重新登录；对应飞书 API scope / 资源权限。
- Windows：文本工作流可迁移；所需运行时 / 服务重新配置；Windows 未实测。
- 验收：先运行 lark-cli --help；按 Skill 做一次最小只读查询，缺少 scope 时明确报错，不发送消息或改动业务数据。
- 安装配方：S1；按固定源版本单项安装；此命令重新取得上游版本，不保证与本机历史副本完全相同。

```powershell
& "$ToolboxPython" "$SkillInstaller" --repo larksuite/cli --path skills/lark-note --ref 1da5768f96ed22e774a09fa2aa60af607d63a99e --name lark-note --dest "$SkillRoot"
```

#### agents-lark-okr · lark-okr

- 用途：管理目标、关键结果与进展。
- 本机来源位置：`~/.agents/skills/lark-okr/SKILL.md`。
- 重装源：[larksuite/cli](https://github.com/larksuite/cli/tree/1da5768f96ed22e774a09fa2aa60af607d63a99e/skills/lark-okr)，目录 `skills/lark-okr`；SKILL.md accessible；本地 SKILL.md 与本次上游版本不同。
- 来源证据：~/.agents/.skill-lock.json 记录 source/sourceUrl/skillPath；原安装时间 2026-06-23。
- 依赖：lark-cli；新机重新登录；对应飞书 API scope / 资源权限。
- Windows：文本工作流可迁移；所需运行时 / 服务重新配置；Windows 未实测。
- 验收：先运行 lark-cli --help；按 Skill 做一次最小只读查询，缺少 scope 时明确报错，不发送消息或改动业务数据。
- 安装配方：S1；按固定源版本单项安装；此命令重新取得上游版本，不保证与本机历史副本完全相同。

```powershell
& "$ToolboxPython" "$SkillInstaller" --repo larksuite/cli --path skills/lark-okr --ref 1da5768f96ed22e774a09fa2aa60af607d63a99e --name lark-okr --dest "$SkillRoot"
```

#### agents-lark-openapi-explorer · lark-openapi-explorer

- 用途：查找尚未封装的飞书原生 API。
- 本机来源位置：`~/.agents/skills/lark-openapi-explorer/SKILL.md`。
- 重装源：[larksuite/cli](https://github.com/larksuite/cli/tree/1da5768f96ed22e774a09fa2aa60af607d63a99e/skills/lark-openapi-explorer)，目录 `skills/lark-openapi-explorer`；SKILL.md accessible；本地 SKILL.md 与本次上游版本一致。
- 来源证据：~/.agents/.skill-lock.json 记录 source/sourceUrl/skillPath；原安装时间 2026-06-23。
- 依赖：lark-cli；新机重新登录；对应飞书 API scope / 资源权限。
- Windows：文本工作流可迁移；所需运行时 / 服务重新配置；Windows 未实测。
- 验收：查到一个官方 API 的方法、路径与所需 scope。
- 安装配方：S1；按固定源版本单项安装；此命令重新取得上游版本，不保证与本机历史副本完全相同。

```powershell
& "$ToolboxPython" "$SkillInstaller" --repo larksuite/cli --path skills/lark-openapi-explorer --ref 1da5768f96ed22e774a09fa2aa60af607d63a99e --name lark-openapi-explorer --dest "$SkillRoot"
```

#### agents-lark-shared · lark-shared

- 用途：配置飞书 CLI 与本机身份认证。
- 本机来源位置：`~/.agents/skills/lark-shared/SKILL.md`。
- 重装源：[larksuite/cli](https://github.com/larksuite/cli/tree/1da5768f96ed22e774a09fa2aa60af607d63a99e/skills/lark-shared)，目录 `skills/lark-shared`；SKILL.md accessible；本地 SKILL.md 与本次上游版本不同。
- 来源证据：~/.agents/.skill-lock.json 记录 source/sourceUrl/skillPath；原安装时间 2026-06-23。
- 依赖：lark-cli；新机重新登录；对应飞书 API scope / 资源权限。
- Windows：文本工作流可迁移；所需运行时 / 服务重新配置；Windows 未实测。
- 验收：先运行 lark-cli auth --help；按 Skill 做一次最小只读查询，缺少 scope 时明确报错，不发送消息或改动业务数据。
- 安装配方：S1；按固定源版本单项安装；此命令重新取得上游版本，不保证与本机历史副本完全相同。

```powershell
& "$ToolboxPython" "$SkillInstaller" --repo larksuite/cli --path skills/lark-shared --ref 1da5768f96ed22e774a09fa2aa60af607d63a99e --name lark-shared --dest "$SkillRoot"
```

#### agents-lark-sheets · lark-sheets

- 用途：读写飞书电子表格。
- 本机来源位置：`~/.agents/skills/lark-sheets/SKILL.md`。
- 重装源：[larksuite/cli](https://github.com/larksuite/cli/tree/1da5768f96ed22e774a09fa2aa60af607d63a99e/skills/lark-sheets)，目录 `skills/lark-sheets`；SKILL.md accessible；本地 SKILL.md 与本次上游版本不同。
- 来源证据：~/.agents/.skill-lock.json 记录 source/sourceUrl/skillPath；原安装时间 2026-06-23。
- 依赖：lark-cli；新机重新登录；对应飞书 API scope / 资源权限。
- Windows：文本工作流可迁移；所需运行时 / 服务重新配置；Windows 未实测。
- 验收：先运行 lark-cli --help；按 Skill 做一次最小只读查询，缺少 scope 时明确报错，不发送消息或改动业务数据。
- 安装配方：S1；按固定源版本单项安装；此命令重新取得上游版本，不保证与本机历史副本完全相同。

```powershell
& "$ToolboxPython" "$SkillInstaller" --repo larksuite/cli --path skills/lark-sheets --ref 1da5768f96ed22e774a09fa2aa60af607d63a99e --name lark-sheets --dest "$SkillRoot"
```

#### agents-lark-skill-maker · lark-skill-maker

- 用途：将飞书 CLI 操作封装成自定义 Skill。
- 本机来源位置：`~/.agents/skills/lark-skill-maker/SKILL.md`。
- 重装源：[larksuite/cli](https://github.com/larksuite/cli/tree/1da5768f96ed22e774a09fa2aa60af607d63a99e/skills/lark-skill-maker)，目录 `skills/lark-skill-maker`；SKILL.md accessible；本地 SKILL.md 与本次上游版本一致。
- 来源证据：~/.agents/.skill-lock.json 记录 source/sourceUrl/skillPath；原安装时间 2026-06-23。
- 依赖：lark-cli；新机重新登录；对应飞书 API scope / 资源权限。
- Windows：文本工作流可迁移；所需运行时 / 服务重新配置；Windows 未实测。
- 验收：生成临时 Skill，检查 CLI 命令与所需 scope，不调用写 API。
- 安装配方：S1；按固定源版本单项安装；此命令重新取得上游版本，不保证与本机历史副本完全相同。

```powershell
& "$ToolboxPython" "$SkillInstaller" --repo larksuite/cli --path skills/lark-skill-maker --ref 1da5768f96ed22e774a09fa2aa60af607d63a99e --name lark-skill-maker --dest "$SkillRoot"
```

#### agents-lark-slides · lark-slides

- 用途：创建和编辑飞书幻灯片。
- 本机来源位置：`~/.agents/skills/lark-slides/SKILL.md`。
- 重装源：[larksuite/cli](https://github.com/larksuite/cli/tree/1da5768f96ed22e774a09fa2aa60af607d63a99e/skills/lark-slides)，目录 `skills/lark-slides`；SKILL.md accessible；本地 SKILL.md 与本次上游版本不同。
- 来源证据：~/.agents/.skill-lock.json 记录 source/sourceUrl/skillPath；原安装时间 2026-06-23。
- 依赖：lark-cli；新机重新登录；对应飞书 API scope / 资源权限；Python（附带模板 / 图标检查脚本）。
- Windows：文本工作流可迁移；所需运行时 / 服务重新配置；Windows 未实测。
- 验收：先运行 lark-cli --help；按 Skill 做一次最小只读查询，缺少 scope 时明确报错，不发送消息或改动业务数据。
- 安装配方：S1；按固定源版本单项安装；此命令重新取得上游版本，不保证与本机历史副本完全相同。

```powershell
& "$ToolboxPython" "$SkillInstaller" --repo larksuite/cli --path skills/lark-slides --ref 1da5768f96ed22e774a09fa2aa60af607d63a99e --name lark-slides --dest "$SkillRoot"
```

#### agents-lark-task · lark-task

- 用途：管理飞书任务与任务清单。
- 本机来源位置：`~/.agents/skills/lark-task/SKILL.md`。
- 重装源：[larksuite/cli](https://github.com/larksuite/cli/tree/1da5768f96ed22e774a09fa2aa60af607d63a99e/skills/lark-task)，目录 `skills/lark-task`；SKILL.md accessible；本地 SKILL.md 与本次上游版本不同。
- 来源证据：~/.agents/.skill-lock.json 记录 source/sourceUrl/skillPath；原安装时间 2026-06-23。
- 依赖：lark-cli；新机重新登录；对应飞书 API scope / 资源权限。
- Windows：文本工作流可迁移；所需运行时 / 服务重新配置；Windows 未实测。
- 验收：先运行 lark-cli --help；按 Skill 做一次最小只读查询，缺少 scope 时明确报错，不发送消息或改动业务数据。
- 安装配方：S1；按固定源版本单项安装；此命令重新取得上游版本，不保证与本机历史副本完全相同。

```powershell
& "$ToolboxPython" "$SkillInstaller" --repo larksuite/cli --path skills/lark-task --ref 1da5768f96ed22e774a09fa2aa60af607d63a99e --name lark-task --dest "$SkillRoot"
```

#### agents-lark-vc · lark-vc

- 用途：查询已结束会议与会议纪要。
- 本机来源位置：`~/.agents/skills/lark-vc/SKILL.md`。
- 重装源：[larksuite/cli](https://github.com/larksuite/cli/tree/1da5768f96ed22e774a09fa2aa60af607d63a99e/skills/lark-vc)，目录 `skills/lark-vc`；SKILL.md accessible；本地 SKILL.md 与本次上游版本不同。
- 来源证据：~/.agents/.skill-lock.json 记录 source/sourceUrl/skillPath；原安装时间 2026-06-23。
- 依赖：lark-cli；新机重新登录；对应飞书 API scope / 资源权限。
- Windows：文本工作流可迁移；所需运行时 / 服务重新配置；Windows 未实测。
- 验收：先运行 lark-cli --help；按 Skill 做一次最小只读查询，缺少 scope 时明确报错，不发送消息或改动业务数据。
- 安装配方：S1；按固定源版本单项安装；此命令重新取得上游版本，不保证与本机历史副本完全相同。

```powershell
& "$ToolboxPython" "$SkillInstaller" --repo larksuite/cli --path skills/lark-vc --ref 1da5768f96ed22e774a09fa2aa60af607d63a99e --name lark-vc --dest "$SkillRoot"
```

#### agents-lark-vc-agent · lark-vc-agent

- 用途：控制会议机器人加入、离开与读取会中事件。
- 本机来源位置：`~/.agents/skills/lark-vc-agent/SKILL.md`。
- 重装源：[larksuite/cli](https://github.com/larksuite/cli/tree/1da5768f96ed22e774a09fa2aa60af607d63a99e/skills/lark-vc-agent)，目录 `skills/lark-vc-agent`；SKILL.md accessible；本地 SKILL.md 与本次上游版本不同。
- 来源证据：~/.agents/.skill-lock.json 记录 source/sourceUrl/skillPath；原安装时间 2026-06-23。
- 依赖：lark-cli；新机重新登录；对应飞书 API scope / 资源权限；事件 / 会议应用能力须现场确认。
- Windows：文本工作流可迁移；所需运行时 / 服务重新配置；Windows 未实测。
- 验收：确认会议机器人与权限配置；实际入会测试需由用户指定测试会议。
- 安装配方：S1；按固定源版本单项安装；此命令重新取得上游版本，不保证与本机历史副本完全相同。

```powershell
& "$ToolboxPython" "$SkillInstaller" --repo larksuite/cli --path skills/lark-vc-agent --ref 1da5768f96ed22e774a09fa2aa60af607d63a99e --name lark-vc-agent --dest "$SkillRoot"
```

#### agents-lark-whiteboard · lark-whiteboard

- 用途：读取和修改飞书画板。
- 本机来源位置：`~/.agents/skills/lark-whiteboard/SKILL.md`。
- 重装源：[larksuite/cli](https://github.com/larksuite/cli/tree/1da5768f96ed22e774a09fa2aa60af607d63a99e/skills/lark-whiteboard)，目录 `skills/lark-whiteboard`；SKILL.md accessible；本地 SKILL.md 与本次上游版本不同。
- 来源证据：~/.agents/.skill-lock.json 记录 source/sourceUrl/skillPath；原安装时间 2026-06-23。
- 依赖：lark-cli；新机重新登录；对应飞书 API scope / 资源权限。
- Windows：文本工作流可迁移；所需运行时 / 服务重新配置；Windows 未实测。
- 验收：先运行 lark-cli --help；按 Skill 做一次最小只读查询，缺少 scope 时明确报错，不发送消息或改动业务数据。
- 安装配方：S1；按固定源版本单项安装；此命令重新取得上游版本，不保证与本机历史副本完全相同。

```powershell
& "$ToolboxPython" "$SkillInstaller" --repo larksuite/cli --path skills/lark-whiteboard --ref 1da5768f96ed22e774a09fa2aa60af607d63a99e --name lark-whiteboard --dest "$SkillRoot"
```

#### agents-lark-wiki · lark-wiki

- 用途：管理飞书知识库节点和权限。
- 本机来源位置：`~/.agents/skills/lark-wiki/SKILL.md`。
- 重装源：[larksuite/cli](https://github.com/larksuite/cli/tree/1da5768f96ed22e774a09fa2aa60af607d63a99e/skills/lark-wiki)，目录 `skills/lark-wiki`；SKILL.md accessible；本地 SKILL.md 与本次上游版本不同。
- 来源证据：~/.agents/.skill-lock.json 记录 source/sourceUrl/skillPath；原安装时间 2026-06-23。
- 依赖：lark-cli；新机重新登录；对应飞书 API scope / 资源权限。
- Windows：文本工作流可迁移；所需运行时 / 服务重新配置；Windows 未实测。
- 验收：先运行 lark-cli --help；按 Skill 做一次最小只读查询，缺少 scope 时明确报错，不发送消息或改动业务数据。
- 安装配方：S1；按固定源版本单项安装；此命令重新取得上游版本，不保证与本机历史副本完全相同。

```powershell
& "$ToolboxPython" "$SkillInstaller" --repo larksuite/cli --path skills/lark-wiki --ref 1da5768f96ed22e774a09fa2aa60af607d63a99e --name lark-wiki --dest "$SkillRoot"
```

#### agents-lark-workflow-meeting-summary · lark-workflow-meeting-summary

- 用途：汇总一段时间的会议纪要。
- 本机来源位置：`~/.agents/skills/lark-workflow-meeting-summary/SKILL.md`。
- 重装源：[larksuite/cli](https://github.com/larksuite/cli/tree/1da5768f96ed22e774a09fa2aa60af607d63a99e/skills/lark-workflow-meeting-summary)，目录 `skills/lark-workflow-meeting-summary`；SKILL.md accessible；本地 SKILL.md 与本次上游版本不同。
- 来源证据：~/.agents/.skill-lock.json 记录 source/sourceUrl/skillPath；原安装时间 2026-06-23。
- 依赖：lark-cli；新机重新登录；对应飞书 API scope / 资源权限。
- Windows：文本工作流可迁移；所需运行时 / 服务重新配置；Windows 未实测。
- 验收：先运行 lark-cli --help；按 Skill 做一次最小只读查询，缺少 scope 时明确报错，不发送消息或改动业务数据。
- 安装配方：S1；按固定源版本单项安装；此命令重新取得上游版本，不保证与本机历史副本完全相同。

```powershell
& "$ToolboxPython" "$SkillInstaller" --repo larksuite/cli --path skills/lark-workflow-meeting-summary --ref 1da5768f96ed22e774a09fa2aa60af607d63a99e --name lark-workflow-meeting-summary --dest "$SkillRoot"
```

#### agents-lark-workflow-standup-report · lark-workflow-standup-report

- 用途：汇总日程与未完成任务。
- 本机来源位置：`~/.agents/skills/lark-workflow-standup-report/SKILL.md`。
- 重装源：[larksuite/cli](https://github.com/larksuite/cli/tree/1da5768f96ed22e774a09fa2aa60af607d63a99e/skills/lark-workflow-standup-report)，目录 `skills/lark-workflow-standup-report`；SKILL.md accessible；本地 SKILL.md 与本次上游版本一致。
- 来源证据：~/.agents/.skill-lock.json 记录 source/sourceUrl/skillPath；原安装时间 2026-06-23。
- 依赖：lark-cli；新机重新登录；对应飞书 API scope / 资源权限。
- Windows：文本工作流可迁移；所需运行时 / 服务重新配置；Windows 未实测。
- 验收：先运行 lark-cli --help；按 Skill 做一次最小只读查询，缺少 scope 时明确报错，不发送消息或改动业务数据。
- 安装配方：S1；按固定源版本单项安装；此命令重新取得上游版本，不保证与本机历史副本完全相同。

```powershell
& "$ToolboxPython" "$SkillInstaller" --repo larksuite/cli --path skills/lark-workflow-standup-report --ref 1da5768f96ed22e774a09fa2aa60af607d63a99e --name lark-workflow-standup-report --dest "$SkillRoot"
```
