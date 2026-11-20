# 我的 Codex 工具箱

从 Mac 换到 Windows，或两台电脑同时使用时，按需要恢复工具。**选用途 → 检查已有 → 补装 → 登录 → 验证**。

盘点日期：2026-11-20。仓库为私有。版本是本机快照，不代表最新版本；Windows 尚未实机验收。

## 直接发给 Windows Codex

在新电脑打开 Codex，复制下面这段。首批建议包括 Git/GitHub CLI、浏览器、飞书文档与表格、Office/PDF 插件。也可以把「已勾选项」改成具体名称。

> 请读取我的私有仓库 https://github.com/wujinyuan622-blip/codex-toolbox 中的 WINDOWS-CHECKLIST.md，在这台 Windows 电脑安装已勾选项和必要依赖。已有可用项跳过，逐项验证，需要我登录时告诉我。

查看或挑选项目请打开 [Windows 安装清单](WINDOWS-CHECKLIST.md)。若 Codex 暂时无法访问私有仓库，可在 Windows 完成 GitHub 授权，或用下面的 ZIP 方式。

## 下载 ZIP 打开（无需先安装 Git）

1. 在 Windows 上登录有权访问此私有仓库的 GitHub 账号，点击 **Code → Download ZIP**，解压到长期保留的位置。
2. 在 Windows 版 Codex 中登录同一 ChatGPT 账号，打开刚解压的文件夹。选择下方任一用途包，或指定单个工具名称。
3. 发送：**读取本仓库。请在 Windows 上恢复「飞书办公」和「文档与数据」，检查已有项，只补缺项和必要依赖。做一次只读验证，把可用、待登录、待适配的项目列给我。**

以后经常更新工具箱，可以改用下列 Git 克隆方式。

## 使用 Git 获取和更新

1. 安装 [Windows 原生 Codex App](https://learn.chatgpt.com/docs/windows/windows-app)，登录自己的账号。
2. 登录自己的 GitHub 账号，获取本仓库。在安装好 Git 和 GitHub CLI 的 PowerShell 中运行：

   ```powershell
   gh auth login
   gh repo clone wujinyuan622-blip/codex-toolbox
   ```

   也可以登录 GitHub 后下载 ZIP 并解压。**已有仓库时直接在该目录打开 Codex**，不要覆盖已有目录。
3. 在 Codex 中打开这个文件夹，复制下面的话，把工具包改成你需要的：

   > 读取 README.md、AGENTS.md、TOOLBOX.md 和 WINDOWS.md。我要在这台 Windows 电脑安装“基础工具、飞书办公、网页与调研”。先检测操作系统、原生/WSL 环境、已有插件与 CLI，跳过可用项，按清单逐项补装。遇到账号登录由我完成；同名工具有多个来源时采用清单推荐来源。完成后做最小可用性验证，把结果写到 local/INSTALL-RESULT-日期.md。不要安装未选择的工具包。

4. 安装结果以 `local/` 的报告为准。缺登录、缺依赖和平台不支持要分别列出。

完整步骤见 [Windows 换机指南](WINDOWS.md)。同一账号的安装/授权状态以新电脑实际显示为准，不假定全部自动同步或全部需要重装。

## 选择工具包

| 工具包 | 用途 | 选择入口 |
|---|---|---|
| 基础工具 | GitHub、运行环境、基本操作 | [基础 CLI](inventory/TOOLS.md#基础环境) |
| 网页与调研 | 搜索、网页、浏览器、社媒读取 | [CLI 安装明细](inventory/TOOLS.md#网页与调研) |
| 飞书办公 | 文档、表格、日历、审批、消息等 | [飞书 CLI](inventory/TOOLS.md#飞书办公) + [Skills](inventory/SKILLS.md) |
| 文档与数据 | Word、Excel、PPT、PDF | [插件明细](inventory/PLUGINS.md) |
| 开发与设计 | 编码、测试、Figma、部署、开发工作流 | [插件](inventory/PLUGINS.md) + [Skills](inventory/SKILLS.md) |
| 视频制作 | 四阶段视频工作流、混剪、音视频工具 | [定制资源](custom/README.md) + [媒体 CLI](inventory/TOOLS.md#视频与音频) |
| 广告分析 | Amazon 审计、报告与校验 | [广告与桌面等新增 Skills](inventory/SKILLS.md#november-skills) |
| 桌面操作 | agent-desktop 与 Windows 平台指南 | [安装与验收](inventory/TOOLS.md#桌面网盘和代码索引) |
| 麟源内部工具 | 飞书审核、证书接入、交付验收 | [三个自用 Skill 的恢复来源](inventory/SKILLS.md#november-skills) |
| 专业 Agents | 按工作领域选择专业角色 | [角色指南](inventory/AGENTS.md) + [270 项 CSV](inventory/agents.csv) |

工具包是推荐组合，不会自动全选。同样可以只说“安装 agent-browser”或“只恢复视频工作流”。

## 报告与资源

- [工具箱总报告](TOOLBOX.md)：盘点口径、迁移重点与推荐组合。
- [87 项本地 Skills](inventory/SKILLS.md) / [机器可读明细](inventory/skills.json)：包含 5 项系统自带，系统项通常不需要自行安装。
- [插件明细](inventory/PLUGINS.md)：配置显式启用与会话可见能力分开记录。
- [CLI 与运行环境](inventory/TOOLS.md)、[MCP 与账号连接](inventory/MCP.md)。
- [通用安装方法](docs/INSTALLATION.md)、[配置模板](config-examples/)、[定制资源](custom/README.md)。
- [验收记录](docs/VERIFICATION.md)：此次在 Mac 上真正检查了什么，以及哪些仍需 Windows 验证。

## 更新与两机共用

在 Mac 上通过 Codex 新建个人 Skill 时，Codex 会在交付时将安装来源或可还原副本加入工具箱，更新 Windows 选装清单并推送到此私有仓库。新项默认未勾选。在 Windows 上也会创建 Skill 时，可对 Windows Codex 说「请把本仓 [用户指令模板](config-examples/AGENTS.md.example) 中的新建 Skill 自动收录约定合并到我的全局 AGENTS.md」。这样两台电脑各自创建的 Skill 都能从同一份清单选装。

工具发生变化时，把名称、来源、版本、依赖和新的验证日期更新到对应清单；定制脚本变化时更新归档及校验。常规更新先 `git status`，确认没有未提交修改后再 `git pull --ff-only`。

项目代码仍在各项目仓库中同步。个人记忆库单独同步，本仓库只提供接入模板。日报、采集等定时任务指定一台电脑运行；插件 Hook 的信任和账号登录在每台电脑分别检查。

本仓库不存密码、密钥、Cookie、认证缓存、聊天历史、业务数据库、模型、业务原素材和正式输出视频。插件必需的通用贴纸与音效见 `custom/`；`local/` 的新机安装结果不提交 Git。
