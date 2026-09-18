# 配置只取需要的片段

这里提供模板，不是现机配置备份。先查看本机配置，已有同名项保持不变；增补前备份文件，改完检查差异。**不要用本目录覆盖整个 `.codex` 或 `config.toml`。**

## 常用路径

| 内容 | Windows 原生 | WSL2 |
|---|---|---|
| 用户配置 | `%USERPROFILE%\.codex\config.toml` | `~/.codex/config.toml` |
| 用户独立 Skills | `%USERPROFILE%\.agents\skills` | `~/.agents/skills` |
| 用户指令 | `%USERPROFILE%\.codex\AGENTS.md` | `~/.codex/AGENTS.md` |
| 本机工具箱示例 | `%USERPROFILE%\Projects\codex-toolbox` | `~/projects/codex-toolbox` |

如设置过 `CODEX_HOME`，配置和用户指令以实际 Codex home 为准；不要为迁移直接改掉现有值。Skills 的 `$HOME/.agents/skills` 与 Codex home 是不同概念。

配置里不要保留 Mac 的 `/Users/...`、Homebrew、`.app` 内部命令或旧虚拟环境路径。TOML 的 Windows 绝对路径宜用正斜杠（如 `C:/Users/名字/...`）或单引号字面量；本地命令先用 `Get-Command` 确认真实位置。相对路径只在对应配置项明确支持时使用。

## 用户指令与私人记忆

[AGENTS.md.example](AGENTS.md.example) 可按需合并到本机用户指令，保留原有内容。它用 `CODEX_MEMORY_DIR` 作为本工具箱约定的记忆库位置；这不是 Codex 内置配置项。

若使用私人 Obsidian 记忆库，先通过你选定的私有方式同步它，在 Windows 用户环境变量中设置 `CODEX_MEMORY_DIR` 为实际路径，再重启 Codex。也可直接在本机 AGENTS.md 写真实位置；不要把私人笔记或机器凭据提交到工具箱。库尚未迁移时照常工作，并把记忆更新记为待补。

## 可选：OpenAI Docs MCP

这是只读公共文档服务，不需要复制旧账号凭据。[官方来源](https://developers.openai.com/learn/docs-mcp)

先在 Settings → MCP servers（或 `codex mcp list`）检查名称和 URL；同一端点已存在就跳过。没有时，在桌面界面添加 Streamable HTTP 服务，URL 为 `https://developers.openai.com/mcp`；也可在 CLI 单独运行：

```powershell
codex mcp add openaiDeveloperDocs --url https://developers.openai.com/mcp
```

若手工修改 TOML，只增补 [mcp-openai-docs.toml](mcp-openai-docs.toml) 的表；已有 `[mcp_servers.openaiDeveloperDocs]` 时先检查而非追加重复表。保存后重启服务/应用，在新任务中请求搜索并读取一页官方文档验收。

其他需要 OAuth 的服务，在桌面版 Authenticate 或 `codex mcp login 服务名` 中重新检查授权。需要令牌的配置只引用本机环境变量名，实际值由本机凭据系统提供，不写入仓库。[MCP 官方说明](https://learn.chatgpt.com/docs/extend/mcp)

## 不迁移到 GitHub 的内容

`auth.json`、API key、Cookie、浏览器资料、私钥、完整日志/会话、缓存二进制、虚拟环境，以及包含真实凭据或机器路径的完整配置。插件和运行时从来源恢复；第三方服务通过新机登录验证。官方将 `auth.json` 视同密码处理。[认证说明](https://learn.chatgpt.com/docs/auth#credential-storage)
