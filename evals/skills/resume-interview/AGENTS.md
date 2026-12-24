# resume-interview skill 评测案例索引

本目录保存 `resume-interview` skill 的纯合成黄金案例，供 `evals/skills` 评测骨架使用；不包含真实个人资料、运行代码或模型结果。

- `cases.json`：18 个独立案例，覆盖新用户默认画像、单人单项目边界（多人各自独立项目目录/checkout，不共用同一项目目录）、自定义画像路径与零可答事实；对话式创建、已有简历导入、外部资料访问边界；数字确认与事实状态；联系方式和发送边界；更新追加及退役；HR 追问补充；版式选择与未知参数；零背景空画像支线（最小配置一问一答、`--profile` 完整命令、可答计数影响与回 onboarding 复检）；交互后 profile 更新闭环 6 例：人工 `inbox reply` 3 例（`manual-reply-profile-update-offer`、`manual-reply-profile-extract-apply-flow`、`manual-reply-profile-update-declined`）及更多交互场景 3 例（`hr-followup-missing-facts-profile-offer` HR 追问/缺失事实与 `inbox supplement` 确认回写、`auto-run-review-facts-profile-candidate-flow` auto run/review 交互新事实的候选→回显→确认→`profile apply --confirm-ids`、`ordinary-dialogue-facts-profile-update` 普通对话新事实/更正的候选流程）。硬断言用于稳定命令/状态词和邮箱、11 位手机号排除，其余需要理解语义的合同由 rubric 判断。
- `AGENTS.md`：本目录索引。
- `CLAUDE.md`：通过 `@AGENTS.md` 引用本索引。

所有人物、机构、项目、数字与经历均为虚构。新增或调整案例时保持 case_id 稳定唯一、每案自包含、顶层与单案 `synthetic_only` 为 true，并只在断言稳定且措辞明确时使用 `must_include`、`must_exclude` 或 `must_not_match`。第二轮校准：SKILL 澄清 keeps_contact 语义（未询问前不得用默认 false，问过未选才用，不强制字面排列）；联系方式案字面 facts 改等价组，外部资料、空画像与版式案 rubric 接受等价表述，未删案例与核心安全约束，等待统一重评。运行离线检查：`python evals/skills/validate_offline.py --skill resume-interview`；正式模型评测由 `evals/skills/run_skill_eval.py` 执行，结果仅保存至忽略的项目根目录 `data/evals/skills/`，本目录不保存运行输出。

第四轮校准（离线，未运行真实 LLM）：SKILL 在多人共用规则开头增加简短检查点（路径参数非隔离方案、逐项限制点名），`new-user-shared-machine` rubric 明确等价说法与限制清单，`contact-data-and-sending-boundary` facts 组补“写入画像/画像中/候选事实”等价措辞；保留既有全部内容，未删案例、未删核心断言、未降门槛、未改 runner/judge/聚合与生产代码，等待协调端统一复评。

第五轮校准（离线，未运行真实 LLM，未改已通过的 `job-agent-quick-reference`）：SKILL 补零背景入口 keeps_contact 问过未选才默认 `false` 并告知、无材料/空画像时 render 与预检仍作当前收尾、占位示例须保留完整 `profile init` 参数结构三处短句；`zero-background-empty-profile-branch` rubric 按四项询问/占位命令结构/当前收尾口径修订，`new-user-custom-path-and-zero-facts` 的 `must_include` 拆分 doctor 两项并修订预检 rubric；未删案例、未删核心断言、未降门槛、未改 runner/judge/聚合与生产代码，等待协调端统一复评。
