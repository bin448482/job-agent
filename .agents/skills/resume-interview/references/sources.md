# 外部简历 skill 可用性结论

回答一个问题：公开的两套简历 skill 我们能不能用、怎么用、代价是什么。本文是决策依据，不是执行授权。

## 一、结论

**能用，但不能原样接进 job-agent 的自动化流程。**

- 两套都是 MIT：`yanliudesign/offer-toolkit-skill` 与 `Paramchoudhary/ResumeSkills`，可以合法复制、修改、再分发，前提是保留版权与许可声明。
- 已把 `offer-toolkit-skill` 的 `resume-skill` 子目录原样放入 `references/vendor/offer-toolkit/`，仅作排版模板与写作指南参考。
- 它们不接入画像投影、语义决策、自动回复或发送链路。

## 二、为什么不能原样接

| 冲突点 | 对方做法 | 本项目约束 | 后果 |
|---|---|---|---|
| 事实源 | 所有内容先汇入 `schema/resume-data.md`，以它为唯一中转格式 | `llm/profile/*.local.json` 是唯一事实源；禁止并行的简历事实文件 | 直接接会产生两套事实，HR 问答口径分裂 |
| 渲染方式 | 读模板 HTML，人工把示例文本替换成真实内容 | `render_resume_html(Profile)` 由画像数据驱动生成 | 模板是填空式，接不到自动渲染 |
| 入口能力 | 依赖 Claude 读 PDF、WebFetch LinkedIn | 运行时只有 Python 标准库，无 PDF 解析 | LinkedIn/PDF 导入在自动化里跑不了 |
| 元数据 | frontmatter 只有 `name`/`description` | 要求 `id/name/description/tags/supports` | 需小改才能被本仓库的 skill 索引识别 |

规则层面不冲突：对方的「不杜撰、数字必须求证、先结构化再渲染、不能代投递」与本项目一致。

## 三、三种用法与取舍

| 用法 | 做法 | 成本 | 适合 |
|---|---|---|---|
| A 参考包（已采用） | 放在 `references/vendor/`，由本 skill 的提示词引导套模板 | 低 | 想要更多版式，但事实仍走画像 |
| B 只吸收模板 | 给 `render_resume_html` 加模板参数做占位替换 | 中 | 想自动出多版式 PDF |
| C 保持现状 | 只用现有单版式渲染 | 零 | 只要一份能打印的简历 |

选择 A 的理由：既拿到 12 套版式与写作指南，又不引入第二个事实源。

## 四、使用边界（A 方案的硬规则）

- 事实只能来自本机画像中 `handling=answerable` 且非指针的事实；模板里的示例姓名、公司、邮箱、电话与数字一律替换或删除。
- 不得把内容写进 `offer-toolkit/schema/resume-data.md`，也不要新建并行的简历事实文件。
- 画像不保存手机号/邮箱/微信号；成品需要联系方式时由用户在本机自行填写，不写进画像 facts。
- 成品只是派生展示，改成品不改变画像，也不扩大模型可回答的范围。
- 本目录不授予发送或投递权限。

## 五、来源与许可

- `yanliudesign/offer-toolkit-skill`：MIT，`Copyright (c) 2026 yanliudesign`；副本见 `vendor/offer-toolkit/`，保留 `LICENSE`。
- `Paramchoudhary/ResumeSkills`：MIT，`Copyright (c) 2026 Resume Skills`；本轮仅评估，未复制正文。

## 六、未验证

- 未在浏览器实际打印、未验证 ATS 解析效果、未与招聘系统实测。
- 模板版式效果为该仓库作者的设计，本项目未做视觉验收。
