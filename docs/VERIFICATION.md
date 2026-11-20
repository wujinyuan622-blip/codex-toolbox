# 交付验收记录

## 2026-11-20 换机清单复核

- 开启新建 Skill 收录前，对照两个全局 Skill 目录中的实际入口和机器清单，87 条路径均匹配。复核发布目标为本人的私有仓库。此基线用于识别后续新增项。

- 新增 [Windows 安装清单](../WINDOWS-CHECKLIST.md)。建议首批的 CLI、四个飞书 Skills、浏览器 Skill 和 Office/PDF 插件已与仓库的安装来源核对。勾选只表示建议选择，Windows 安装和登录结果由新机记录。

- 以同一路径集合逐项核对本机 87 个 Skill 的 SHA256，较 9 月新增 9 个、移除 1 个系统项。对照配置的 20 个启用插件、4 个 MCP 条目和 270 个角色文件名；另记会话提供的插件来源。CLI 版本列来自本机命令或包管理器。
- 2 个私有项目 Skill 的源文件逐一匹配固定 GitHub 提交。新增的交付验收 Skill 从本机归档。广告包 124 个文件逐一对照本机 SHA256 与固定上游 Git blob，恢复明细只包含文件映射及摘要。
- 仓库校验覆盖现行清单、配置片段、归档校验和、相对链接及语法。Windows 登录、PowerShell 安装、真实 GUI 和业务流程仍需目标机验收。

## 2026-09-18 初始归档记录

以下为原 Mac 当日检查结果，Python 3.12.13。

## 已执行的资源检查

| 检查 | 结果 | 范围 |
|---|---|---|
| Batch Video Remix 原有测试 | 3 / 3 通过 | 归档副本，未改本机已安装工具 |
| 四 Skill 插件 smoke | 58 / 58 通过 | `verify --level smoke` |
| 插件布局与友好审核入口 | 8 / 8 通过 | `tests.test_skill_layout`、`tests.test_friendly` |
| 音效清单、文件哈希与规划 | 9 / 9 通过 | 脱敏后仍与 Schema 和生产资源一致 |
| 贴纸库原有完整性测试 | 1 通过、12 失败 | 失败均为主动排除的商品参考画面 `preview.mp4`；不是完整通过 |

资源归档中的 [机器可读记录](../custom/provenance/verification.json) 和 [迁移说明](../custom/README.md) 保存具体边界。生产贴纸 PNG / Alpha MOV / 音效保留；含原商品参考画面的审核视频排除，因此预览相关功能与相应测试受限。没有为获得全绿结果而改写原测试。

## 仓库静态验收

运行：

```text
python scripts/verify_toolbox.py
```

需要 Python 3.11+。使用 uv 管理 Python 的新机可用 `uv run --python 3.12 python scripts/verify_toolbox.py`。

校验范围：79 项 Skill 与 270 项 Agent 清单；JSON / TOML / Python 语法；维护文档的相对链接；本地 Marketplace 与四 Skill 目录；归档全文件 SHA256；常见凭据模式、禁止文件名、原机个人路径与大文件限制。

最终检查通过：340 个交付文件、79 项 Skills、270 项 Agents；320 个归档文件的 SHA256 全部匹配。额外检查了明文口令/令牌赋值、邮箱和 SSH 地址模式，未发现匹配；本机结果、认证文件与运行缓存已确认被 Git 忽略。

检查器不会访问私人账号，不会安装任何工具，不会执行归档业务脚本。凭据模式扫描是有限检查，另结合人工审阅和按白名单选择归档内容，不能声称穷尽所有秘密。

## 未验证与后续

- Windows 原生 / WSL2 / PowerShell 真实安装尚未执行；仅核对当前官方资料、上游文件和本机 CLI 帮助。
- Mac 专用 GUI、Apple Silicon 配音依赖不能直接当成 Windows 能力；新机需选择适配实现。
- 第三方连接、浏览器登录、账号配额与全部 Agent Reach 渠道未逐一重新探活。
- 没有运行全部视频测试、真实商品批处理、完整 TTS / 模型流水线或原生剪辑软件回读。
- 新机结果应写 `local/INSTALL-RESULT-YYYY-MM-DD.md`，与这份 Mac 交付检查分别记录。

## 可重复维护

更新清单时修正快照数量和日期；更新归档时复核脱敏范围及原署名，重新生成 `custom/SHA256SUMS` 并执行受影响的现有测试。归档目录在 Git 中关闭文本换行转换，Windows 签出后仍可检查同一份原始字节哈希。
