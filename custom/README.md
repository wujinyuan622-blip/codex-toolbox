# 本地定制资源与换机恢复

核验日期：2026-09-18。这里是**私有恢复副本**，只修改归档副本，不改本机原工具。通用安装步骤见 [Windows 指南](../WINDOWS.md)。

2026-11-20 增补 [麟源工具交付验收](skills/linyuan-release-check/SKILL.md)，保留本机两个源文件。另两个麟源 Skill 从用户自己的私有源码仓库按固定提交恢复，详见 [Skills 明细](../inventory/SKILLS.md)。

## 已归档内容

| 目录 | 来源与用途 | 归档范围 | 换机限制 |
|---|---|---|---|
| [skills/batch-video-remix](skills/batch-video-remix/SKILL.md) | 本机 `~/.codex/skills/batch-video-remix`；已有项目记忆确认是本地创建的批量 FFmpeg 混剪 Skill | 完整 7 文件：入口、Agent 元数据、配置、2 篇说明、脚本、测试 | 需要 Python 3.10+、FFmpeg/FFprobe；生成的 `.command` 是 Mac 启动器，Windows 用 Python 命令；Windows 渲染未验证 |
| [skills/deploy-proxy-network](skills/deploy-proxy-network/SKILL.md) | 本机同名 Skill；来源仓库未确认 | 完整 6 文件，包含部署、交付、操作参考；已去掉具体代理端点 | 这是部署说明，不含真实服务器/账号配置；远端 Linux、SSH、xray/GOST 等需另行准备；历史端口分配是原工作流约定，不能当成新服务器现状 |
| [skills/mediacrawler](skills/mediacrawler/SKILL.md) | 本机同名 Skill；为 [NanmiCoder/MediaCrawler](https://github.com/NanmiCoder/MediaCrawler) 提供使用指导 | 完整 3 文件；没有打包 MediaCrawler 上游代码或登录态 | 在新机按当前上游说明另装程序及浏览器，登录需重新授权；不把 Skill 已复制当成爬虫可用 |
| [skills/karpathy-guidelines](skills/karpathy-guidelines/SKILL.md) | 本机 Codex 适配版本；原文署名 Forrest Chang 与 Andrej Karpathy | 完整 2 文件，保留归属说明 | 纯工作规则，仍受当前用户要求和项目规则约束；没有新增第三方运行时 |
| [plugins/four-skill-video-workflow](plugins/four-skill-video-workflow/.codex-plugin/plugin.json) | `Documents/麟源混剪v2/麟源混剪V1.0.2/plugins/four-skill-video-workflow` | 原版插件 manifest、4 个 Skills、共享 Python、Schema、测试、文档、预设与生产素材 | 包结构可搬迁；Windows 完整视频/TTS/剪映工作流未实机验收；15 个参考画面审核预览未归档 |

`define-goal` 已确认有官方上游入口，由总清单记录安装源，未重复归档。其余可从已确认上游恢复的第三方工具由总清单管理，不复制整个插件缓存。

原包作者 `Sean`、原文署名及原包授权说明均保留。上述本地目录没有独立的通用再分发许可证时，本仓库不替它们新增许可证，也不声明公开再分发权。SFX 的授权字段属于原包历史记录，本次没有重新核验外部授权。

## 安装时保留整个目录

独立 Skill 必须复制整个目录，包含 `scripts/`、`references/`、`assets/`、`agents/` 和测试；不要只复制 `SKILL.md`。同名工具已存在时先比较版本，按照根目录安装指南处理。

四 Skill 插件必须整体安装；它们使用插件内的相对 Python 依赖，不能拆成四个孤立文件夹。原市场文件保留为 [`.agents/plugins/marketplace.json`](.agents/plugins/marketplace.json)，市场名 `linyuan-remix`，插件名 `four-skill-video-workflow`，版本 `1.0.2`；其 `source.path` 是相对本目录的 `./plugins/four-skill-video-workflow`。

在工具箱仓库根目录执行前，先运行 `codex plugin --help`、`codex plugin marketplace list` 和 `codex plugin list` 检查当前版本与登记情况。没有同名市场/插件时：

```powershell
codex plugin marketplace add .\custom
codex plugin add four-skill-video-workflow@linyuan-remix --json
codex plugin list
```

命令来自原包安装说明，并已由本工具箱主报告核对本机 CLI；新机仍以自身 `--help` 为准。若同名市场指向旧 Mac 路径，先比较记录并处理路径，不能直接把本机 `config.toml` 整份覆盖到 Windows。安装后新建 Codex 任务，确认四个 Skills 能被识别；插件登记成功不等于视频生产已验证。

## 保留的生产素材与省略的内容

- 保留 40 个 PNG、15 个透明 Alpha MOV、12 个 MP3，共约 76.68 MiB；它们是原插件预设依赖。单文件最大约 11.14 MiB。
- 省略 15 个贴纸目录中的 `preview.mp4`，共约 47.75 MiB。预设元数据说明部分审核视频叠加原商品参考画面；它们不是生产 Alpha 动画。具体路径、大小、哈希见 [省略清单](provenance/excluded-review-previews.json)。
- 省略 `.DS_Store`、`__pycache__` 等运行产物；没有复制 Job、成片、客户原素材、TTS 模型、环境目录、凭据、Cookie 或机器认证文件。
- 原版文件回执移到 [provenance/four-skill-original-release-receipt.json](provenance/four-skill-original-release-receipt.json)，仅留作原包溯源，**不能验证这个经过脱敏和排除的快照**。本快照以 [SHA256SUMS](SHA256SUMS) 为准。

缺少 `preview.mp4` 会使审核预览不可用，并使原版 `tests.test_sticker_preset_library` 的相应完整性检查失败。不能静默忽略该失败或称整个预设库完整。若以后需要这些预览，在独立私有目录恢复已获准的原文件，并按省略清单核对哈希；也可另做不含商品画面的预览并正式更新预设，但那是新的变更，需要重新审核。

## 脱敏与内容差异

所有脱敏文件列在 [redaction-files.json](provenance/redaction-files.json)：

- 代理参考中的具体外部 IP 端点改为 `<proxy_host>`，没有保留真实连接参数。
- SFX 来源集合/源文件名与贴纸参考视频名称改为明确占位符，保留素材哈希、用途、署名/授权记录与生产文件路径；SFX Schema 中对应的来源集合常量同步替换，以保持清单校验一致。
- 2 个历史校准 fixture 的 Job/Product 标识与检索关键词改为 `example` 值，保留数据结构、数值范围和分类规则；它们不能再用作还原原商品校准结果的依据。

插件代码、4 个 Skill 入口及 manifest 与已安装的 `1.0.2` 缓存逐文件对比一致；差异为上述脱敏、预览排除和回执位置。归档版只通过下列实际检查，不把模板占位符写成已完成新机运行配置。

## 本次验证结果

环境：macOS，Python 3.12.13。全部检查在归档副本运行，没有安装或替换本机插件。

| 检查 | 本次结果 |
|---|---|
| Python AST / JSON 解析 | 已通过；96 个 Python 文件、109 个 JSON 文件 |
| Batch Video Remix 原有测试 | 3 / 3 通过 |
| 四 Skill 插件 `verify --level smoke` | 58 / 58 通过 |
| 插件目录布局和 Gate 0 / 友好审核入口测试 | 8 / 8 通过 |
| SFX 清单、素材哈希和规划测试 | 9 / 9 通过；覆盖脱敏清单与同步后的 Schema |
| 原贴纸素材完整性测试 | 13 个中 1 个通过、12 个失败，全部失败为省略的 `preview.mp4`；无其他错误 |
| 凭据前缀、私钥头、个人绝对路径、具体外部 IP 扫描 | 未发现残留；这是有限静态检查，不声称能穷尽所有敏感信息 |
| Windows、真实商品、完整音视频生产、完整测试集、原生剪辑软件回读 | 未运行 |

复核命令（在对应目录执行，Windows 的 Python 命令按本机实际安装选择 `python`；只有实际安装了 Python Launcher 才使用 `py -3`。采用 uv 路线时，把 `python` 替换为 `uv run --python 3.12 python`，不能假设存在 `py` 启动器）：

```powershell
# custom/skills/batch-video-remix
python -m unittest discover -s tests -p test_video_batch.py -v

# custom/plugins/four-skill-video-workflow
python scripts/tiktok-remix.py verify --level smoke --report "$env:TEMP\remix-smoke.json"
python -m unittest tests.test_skill_layout tests.test_friendly -v
python -m unittest tests.test_sfx_packaging -v
```

机器可读的摘要见 [verification.json](provenance/verification.json)。`SHA256SUMS` 使用相对 `custom/` 的路径；覆盖除清单本身之外的全部归档文件。

## Windows 的具体边界

1. 通用 CLI 使用延迟导入，不因存在 Mac 专用代码就断言全部命令不可用；结构安装、`--help`、smoke 和最小输入检查仍需在 Windows 跑一遍。
2. 可选 Mac CapCut GUI 路径依赖 `fcntl`、`/usr/bin/sips` 和 Mac GUI 能力，不能直接用于 Windows；Windows 剪映路径属于另一个需要现场验收的适配。
3. 历史音频基线是 Apple Silicon + MLX-Audio/Kokoro。Windows 必须另行配置受支持的 TTS 与模型，并重新做声音、时间轴和授权验收；不复制 Mac 的 `.tools` 环境。
4. 部分贴纸重建脚本使用本机图形/字体环境。已保留可直接使用的 PNG/Alpha MOV，重新渲染预设时需核对字体、Pillow/FFmpeg 和路径。
5. 素材分类包含符号链接/索引操作；Windows 权限、中文路径、FFmpeg 字幕字体和编码均需实机确认。历史测试通过不等于这台新电脑通过。
