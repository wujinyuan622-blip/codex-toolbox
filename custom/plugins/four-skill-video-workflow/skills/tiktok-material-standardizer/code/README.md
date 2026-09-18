# 素材标准化代码目录规则

本目录是 `tiktok-material-standardizer` 的专属实现位置。

当前运行实现是：

- `skills/tiktok-material-standardizer/code/materials.py`

旧入口仍保留为兼容层：

- `tiktok_remix/materials.py`
- `python3 -m tiktok_remix materials ...`

兼容层必须确保 CLI、导入路径和测试行为不变。

## 可放入本目录

- 只服务素材标准化的扫描、切片、联系表、质量、裁切和报告逻辑。

## 不放入本目录

- Job 初始化和校验；
- JSON/schema 通用校验；
- FFmpeg 通用封装；
- 跨多个 Skill 复用的路径、哈希、报告工具。
