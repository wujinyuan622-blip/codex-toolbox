# Codex 工具箱总报告

日期：2026-11-20。用途：在 Windows 新电脑按需恢复，同时保留原 Mac 环境。

## 本机盘点

| 层级 | 快照 | 明细 |
|---|---:|---|
| 本地 Skill 文件 | 87（5 个系统项，82 个非系统项） | [Skills](inventory/SKILLS.md) |
| 本地 Skill 名称 | 86（有同名不同内容） | [来源与安装指引](inventory/SKILLS.md) |
| 配置中显式启用插件 | 20 | [插件](inventory/PLUGINS.md) |
| 当前会话可见其他插件能力 | 单列，不能与启用配置混为一谈 | [插件](inventory/PLUGINS.md) |
| 专业 Agent 配置 | 270 | [角色列表](inventory/AGENTS.md) |
| CLI、运行时、npm 附加工具 | 逐项记录版本与用途 | [工具](inventory/TOOLS.md) |
| 显式 MCP 配置 | Codex 4 项（其中 1 项禁用）；mcporter 1 项 | [MCP](inventory/MCP.md) |

盘点基于文件、安装来源锁、本机命令版本、配置白名单字段和本次会话暴露的能力。插件缓存、配置启用、会话可见、授权有效、任务验收是不同状态。未进行全部第三方账号的在线探活。

## 推荐选择

| 包 | 首批选择 | 需要时再添加 | 验收目标 |
|---|---|---|---|
| 基础工具 | Codex App、Git、GitHub CLI | Node 24+、Python 3.12、uv 按所选包依赖安装 | 能登录并读取私有仓库 |
| 网页与调研 | agent-browser、Agent Reach | OpenCLI、Crawl4AI、Firecrawl、mcporter | 打开普通网页；所选平台能读取授权可见内容 |
| 飞书办公 | lark-cli、lark-shared、实际需要的 lark-* | 其余飞书 Skills | auth status 有效，一次用户授权范围内的只读操作 |
| 文档与数据 | Anthropic document-skills 中对应格式的 Skill | OpenAI 文档插件、Template Creator、Google Drive | 生成或读取一个小样本文件 |
| 开发与设计 | 选用前后端/测试 Skills；Superpowers、Ponytail 任选所需 | Figma、Sites、部署工具 | 新任务可发现所选 Skill，必要服务已连接 |
| 视频制作 | FFmpeg/FFprobe、所选混剪 Skill 或四 Skill 插件 | yt-dlp、模型、配音运行环境 | 先做短样本；全流程未在 Windows 验证 |
| 桌面、广告及内部工具 | agent-desktop + Windows 平台 Skill、Amazon 广告组合或具体麟源 Skill | [逐项选择](inventory/SKILLS.md#november-skills) | 桌面只读快照、样例广告校验或测试项目验收 |
| 专业 Agents | 按领域选具体角色 | 其余 270 项角色 | 新任务实际提供所选角色 |

各包可以只选一部分。安装 Skill 不等于已经安装它调用的 CLI；安装插件也不等于第三方账号已授权。

## 迁移中需要保留的内容

- 定制资源见 [custom/](custom/README.md)：完整必要目录、原署名、迁移限制与脱敏说明。
- 通用规则与记忆入口使用 [配置模板](config-examples/)，填入新电脑路径后逐项合并。
- 第三方工具保留来源与安装方法；现机版本仅作复现参考。未知来源和未验证状态有明确标记。
- 不同步整个 `.codex`、插件缓存、虚拟环境、`node_modules`、浏览器 profile 或认证状态。

## 去重原则

| 重叠能力 | 新机处理 |
|---|---|
| 系统与独立 openai-docs | 优先新机系统提供者；旧版本不自动覆盖 |
| 独立 PDF Skill 与 PDF 插件 | 优先已选 Anthropic PDF Skill，按特定功能再选择其他来源 |
| systematic-debugging 与 Superpowers | 选择一个主动使用的来源，保留来源记录 |
| 独立 figma-use 与 Figma 插件 | Figma 连接需求以当前插件及其 Skill 为准 |
| bundled/curated 的同名插件 | 根据新机 Installed 与实际可调用能力决定，不复制两个缓存 |

## 平台状态与验收边界

Windows 原生 Codex App 已有官方支持；WSL2 是可选独立环境。[官方说明](https://learn.chatgpt.com/docs/windows/windows-app)

本次交付验证仓库结构、清单、归档、静态语法与可在本机运行的相关检查；不宣称已在 Windows 完成安装。任何新机验收都要记录系统、实际版本、账号状态和真实结果。详见 [Windows 指南](WINDOWS.md) 与 [本次验收](docs/VERIFICATION.md)。
