# 外部简历 skill 可用性结论

说明外部简历 skill 的可用性、中文写作方法来源与模板取舍。本文是决策依据，不是执行授权。

## 一、结论

**能用，但不能原样接进 job-agent 的自动化流程。**

- 两套都是 MIT：`yanliudesign/offer-toolkit-skill` 与 `Paramchoudhary/ResumeSkills`，可以合法复制、修改、再分发，前提是保留版权与许可声明。
- 已把 `offer-toolkit-skill` 的 `resume-skill` 子目录原样放入 `references/vendor/offer-toolkit/`，仅作排版模板与写作指南参考。
- 它们不接入画像投影、语义决策、自动回复或发送链路。
- 中文写作另借鉴 MIT 项目 `LofiSu/OfferHunter` 与 `wanyichen06/LLMInternSkill` 的方法；仅用自己的话归纳，未复制其模板或整段正文。

## 二、为什么不能原样接

| 冲突点 | 对方做法 | 本项目约束 | 后果 |
|---|---|---|---|
| 事实源 | 所有内容先汇入 `schema/resume-data.md`，以它为唯一中转格式 | `llm/profile/*.local.json` 是唯一长期事实源；本项目的 ResumeData JSON 只在确认后从 profile 生成，可校验、可重建，不独立维护事实 | 直接把外部 schema 当事实源会产生两套事实，HR 问答口径分裂 |
| 渲染方式 | 读模板 HTML，人工把示例文本替换成真实内容 | `render_resume_html(Profile)` 由画像数据驱动生成 | 模板是填空式，接不到自动渲染 |
| 入口能力 | 依赖 Claude 读 PDF、WebFetch LinkedIn | 运行时只有 Python 标准库，无 PDF 解析 | LinkedIn/PDF 导入在自动化里跑不了 |
| 元数据 | frontmatter 只有 `name`/`description` | 要求 `id/name/description/tags/supports` | 需小改才能被本仓库的 skill 索引识别 |

规则层面不冲突：对方的「不杜撰、数字必须求证、先结构化再渲染、不能代投递」与本项目一致。

## 三、三种用法与取舍

| 用法 | 做法 | 成本 | 适合 |
|---|---|---|---|
| A 参考包（已采用） | 放在 `references/vendor/`，由本 skill 的提示词引导套模板 | 低 | 想要更多版式，但事实仍走画像 |
| B 内置中文版式（本轮实现） | `render_resume_html(profile, *, template="default")` 选择 default / timeline / modern，共用正文与集中样式表 | 低 | 希望由画像确定性地产生中文 HTML |
| C 兼容旧版 | 省略 template，原 default 输出字节不变 | 零 | 沿用既有调用与单栏展示 |

保留 A 作设计参考，同时采用 B 提供中文原生版式；模板是可替换的设计产物，事实与方法论不变，不引入第二个事实源。内置版式由本项目 CSS 实现，不是 vendor 英文模板的复制品；default 为输出兼容保留原 CSS，新版式使用 A4、中文字体栈和约 1.7 行高。

## 四、使用边界（A 方案的硬规则）

- 事实只能来自本机画像中 `handling=answerable` 且非指针的事实；模板里的示例姓名、公司、邮箱、电话与数字一律替换或删除。
- 不得把内容写进 `offer-toolkit/schema/resume-data.md`。本项目 `data/resume/<姓名>-resume.json` 是 profile 的可重建交换副本，不是并行事实源。
- 画像不保存手机号/邮箱/微信号；成品需要联系方式时由用户在本机自行填写，不写进画像 facts。
- 成品只是派生展示，改成品不改变画像，也不扩大模型可回答的范围。
- 本目录不授予发送或投递权限。

## 五、来源与许可

- `yanliudesign/offer-toolkit-skill`：MIT，`Copyright (c) 2026 yanliudesign`；副本见 `vendor/offer-toolkit/`，保留 `LICENSE`。
- `Paramchoudhary/ResumeSkills`：MIT，`Copyright (c) 2026 Resume Skills`；本轮仅评估，未复制正文。
- `LofiSu/OfferHunter`：MIT；参考其 README 与 `skills/resume-engineering/SKILL.md` 的页首亮点、代表作自我介绍、四行 STAR、JD 选材与 BOSS 交付顺序。来源：`https://github.com/LofiSu/OfferHunter`。
- `wanyichen06/LLMInternSkill`：MIT；参考其 README 与 `SKILL.md` 的证据约束、原型与上线区分、无指标时写交付/验证、开源学习项目须复现改造后再举证的边界。来源：`https://github.com/wanyichen06/LLMInternSkill`。

### 为什么不直接采用其 LaTeX 模板

本机命令发现未找到 XeLaTeX，项目也没有声明其编译环境，直接接入会新增排版工具依赖。这些方案的模板与示例偏向实习求职，不能代替按本人工作/实习经历选材；它们以简历或材料文件为入口，与本项目唯一画像、事实确认和可答权限链路脱节。因此只吸收方法，以现有 Python 单文件 HTML 渲染为交付路径，不安装 XeLaTeX、不复制 LaTeX 模板，也不引入其匹配评分或其他求职流程。

## 六、未验证

- 未在浏览器实际打印、未验证 ATS 解析效果、未与招聘系统实测。
- 模板版式效果为该仓库作者的设计，本项目未做视觉验收。
