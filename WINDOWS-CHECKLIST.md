# Windows Codex 安装清单

在 Windows Codex 里说「安装已勾选项」即可采用下面的首批建议。也可以直接说「只装飞书」或「在已勾选项上加 FFmpeg」，以聊天里最后指定的选择为准。无需编辑本文件。

选择「全部安装」时，使用 [Windows 全选清单](WINDOWS-ALL.md)，其中逐项标明补装、核对内置及仅供参考的范围。

## 建议首批

- [x] **Git** 和 **GitHub CLI**（`gh`） · 读取和更新私有工具箱。
- [x] **agent-browser** · 安装同名 CLI、独立 Skill 和所需浏览器，补齐兼容的 Node.js 与 npm。用它打开 example.com 并读取页面标题。
- [x] **飞书** · 安装 `lark-cli`（官方包 `@larksuite/cli`）和 `lark-shared`、`lark-doc`、`lark-sheets`、`lark-base` 四个 Skills。登录后读取一份已有权限的文档或表格。
- [x] **Word、Excel、PPT、PDF** · 插件 `document-skills@anthropic-agent-skills`。在新会话确认四种 Skill 可见，用一个临时文档做读写验证。

## 常用加选项

- [ ] **网页与社媒调研** · `agent-reach` CLI 和同名 Skill。运行 `agent-reach doctor`，按指定渠道补依赖。
- [ ] **浏览器登录态调研** · OpenCLI（`@jackwener/opencli`）和 Browser Bridge 扩展。
- [ ] **桌面操作** · `agent-desktop` CLI、核心 Skill 和 Windows 平台 Skill `agent-desktop-windows`。
- [ ] **视频工具** · FFmpeg（含 ffprobe）、yt-dlp。
- [ ] **视频混剪** · 私有插件 `four-skill-video-workflow@linyuan-remix`；独立批处理 Skill 可另点名 `batch-video-remix`。
- [ ] **Python 环境** · uv 和 Python 3.12。已有可用解释器时优先复用。
- [ ] **代码索引** · CodeGraph（`@colbymchenry/codegraph`）和 `codegraph` MCP。
- [ ] **开发文档查询** · `context7@context7-marketplace`。
- [ ] **飞书扩展** · 按名称加选，例如 `lark-calendar`、`lark-approval`、`lark-task`。
- [ ] **广告分析** · `ads`、`ads-amazon`、`ads-report`、`ads-validate`，也可单选并补共用核心。
- [ ] **公司内部 Skills** · 按名称选择 `linyuan-feishu-approval`、`linyuan-certificate-authenticator`、`linyuan-release-check`。安装后按各自说明验收。

## 给执行安装的 Codex

1. 在 Windows 原生环境检查现有工具。名为「只装」的请求替换首批建议；名为「加装」的请求在原选择上追加。只补所选项及必要依赖，保留已有配置。
2. 按仓库的 [CLI 安装来源](inventory/TOOLS.md)、[独立 Skill 来源与逐项验收](inventory/skills.json)、[插件来源与准确 ID](inventory/PLUGINS.md) 和 [私人视频插件说明](custom/README.md) 操作。安装插件所带的 Skills 时按插件整体恢复。
3. 需要 GitHub、飞书等授权时请用户在本机登录，并继续处理其余独立项。平台不支持或需要桌面点击时，记录具体项目和所需操作。
4. 逐项做最小功能验证，汇报「已可用、待登录、待处理」和原因。将实际版本和结果写入工具箱本地的 `local/INSTALL-RESULT-YYYY-MM-DD.md`，同日已有记录则追加。

选择表外项目时可直接报全名。全部条目见 [本地 Skills](inventory/SKILLS.md)、[插件](inventory/PLUGINS.md)、[CLI](inventory/TOOLS.md)、[MCP 与连接器](inventory/MCP.md) 和 [专业角色](inventory/agents.csv)。
