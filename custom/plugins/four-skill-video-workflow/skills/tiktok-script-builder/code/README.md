# 脚本生成代码目录规则

本目录是 `tiktok-script-builder` 的专属实现位置。

当前运行实现是：

- `skills/tiktok-script-builder/code/scripts.py`

旧入口仍保留为兼容层：

- `tiktok_remix/scripts.py`
- `python3 -m tiktok_remix scripts ...`

兼容层必须确保 CLI、导入路径和测试行为不变。

## 可放入本目录

- 只服务脚本生成、模板判断、事实引用、禁用词和脚本报告的逻辑。

## 不放入本目录

- Job 初始化和校验；
- 素材处理；
- 音频生成；
- 时间线、渲染或编辑器交接。
