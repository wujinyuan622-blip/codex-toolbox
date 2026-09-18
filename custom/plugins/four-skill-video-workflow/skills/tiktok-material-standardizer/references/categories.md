# 素材分类

## 整条素材分类

完整文件先按可见主体和主要场景进入一个或多个逻辑目录：

- `pain_problem`：疼痛、动作受限或生活被打断；
- `product_showcase`：产品、包装、标签、库存或质地；
- `usage_demo`：打开、取用、涂抹、推匀、按摩或吸收过程；
- `result_state`：舒适状态、行动改善、生活回归或前后对比；
- `lifestyle`：人物、家庭、工作、运动或护理环境；
- `proof_context`：评论、原理、专家、成分或对比；
- `cta_offer`：购物车、价格、折扣、组合和转化画面；
- `editing_auxiliary`：音频、音效、模板、抠像和剪辑资产；
- `other_product`：明确其他商品；
- `manual_review`：无法可靠判断。

整条素材分类只决定文件组织和是否继续切镜，不能直接授权下游使用精确时间段。

| 分类 | 用途 |
|---|---|
| Hook | 吸引注意力的开头；可同时带 Problem 标签 |
| Problem | 用户痛点、错误或不想要的状态 |
| Product | 产品、包装、库存或成分 |
| Demo | 产品使用或过程展示 |
| Result | 可见结果或前后对比 |
| Proof | 证言、专家支持或证据 |
| Offer | 价格、折扣或组合 |
| CTA | 购买或下一步行动提示 |

## Skill 1 v2 细分用途

- Hook：`pain_shock`、`question_open`、`visual_anomaly`、`contrast_hook`
- Problem：`pain_expression`、`movement_limitation`、`standing_difficulty`、`stair_difficulty`、`work_interruption`、`sleep_interruption`、`pain_location`、`lifestyle_pain`、`principle_context`、`comparison_reference`
- Product：`full_packshot`、`handheld_packshot`、`packaging_label`、`brand_readable`、`product_name_readable`、`texture_closeup`、`ingredient_explanation`
- Demo：`open_container`、`dispense`、`initial_apply`、`spread`、`massage`、`absorption_surface`、`area_demo`
- Result：`movement_improvement`、`comfort_state`、`before_after`、`lifestyle_return`
- CTA：`review_testimonial`、`price_offer`、`product_link`、`cart_prompt`、`product_hero`、`buy_now`

精确镜头还必须保存身体部位、动作阶段、景别、拍摄角度、商品可见程度、品牌/品名可读性、主体位置和9:16裁切适配。这些字段与 Hook/Product/Demo 等叙事用途并列，不能压缩成自由文本标签。

用途、商品身份和风险必须分开保存。`comparison_reference`、`ingredient_explanation`、`review_testimonial` 只能进入人工审核范围，不能自动变成商品事实或功效证明。

根据每个候选素材的三帧联系表分类。文件夹关键词只能作为兜底参考，不能覆盖可见证据。构建前，确认每个候选素材在 `materials/selection.json` 中都有有效 `category`、已完成视觉审核，并且 `licensed: true`。
