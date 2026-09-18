# MCP 与账号连接

日期：2026-09-18。只记录安全元数据；没有复制配置中的完整环境变量、凭据或个人端点。

## 显式配置快照

| 配置位置 | 名称 | 状态证据 | 换机处理与验收 |
|---|---|---|---|
| Codex | node_repl | 配置存在，命令引用 Mac App 运行时绝对路径 | 由 Windows App 的相关功能提供；不复制 Mac 进程入口。新机会话检查实际工具暴露 |
| Codex | computer-use | 显式禁用 | 不自动开启旧服务。需要桌面操作时检查 Windows 当前插件支持与系统授权 |
| Codex | openaiDeveloperDocs | 远程主机 developers.openai.com；本会话真实完成检索 | 用 [安全配置示例](../config-examples/) 逐项合并；新会话搜索并获取一页官方文档 |
| mcporter | exa | 配置主机 mcp.exa.ai；本次未执行查询探活 | 选中全网搜索后按 [mcporter](TOOLS.md#网页与调研) 和服务官方说明重新配置；一次无敏感词查询验证 |

插件还可动态提供 MCP，不必为每个插件再手工写一份服务器配置。全局 npm 中存在 MCP 包也不代表它已接入 Codex，详见 [附加工具](TOOLS.md#附加工具与非必装依赖)。

## 账号连接

Codex 使用正常账号登录；GitHub 使用 `gh auth login`；飞书使用当前 CLI 的登录流程；Google Drive、Figma、Sites 等以新机插件显示为准。先查看已连接状态，缺少授权再连接。

认证缓存可能位于本机文件或系统凭据库；本仓库只存操作说明，不复制这些文件。[Codex 认证说明](https://learn.chatgpt.com/docs/auth)

浏览器平台在新电脑浏览器登录；OpenCLI 扩展也需在该浏览器确认连接。不将旧 Chrome profile 或 Cookie 文件提交到 GitHub。
