# 最小示例

准备两个不在项目目录内的文件夹：

```text
demo-input/
├── videos/          # 原始视频
└── product-images/  # 商品正面、背面、标签图
```

在项目根目录运行：

```bash
python3 -m tiktok_remix friendly gate0 demo-input/videos demo-input/product-images
```

预期结果：对话内显示视频/图片数量、默认输出设置、缺失的语言和商业授权，以及 Skill 1 的 A/B/C 方案。此步骤不会分析视频、计算素材哈希或创建 Job。

示例不附带商品素材，避免把私人素材或授权不明内容装入发行包。
