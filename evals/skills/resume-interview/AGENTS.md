# resume-interview skill 评测案例索引

本目录保存 `resume-interview` skill 的纯合成黄金案例，供 `evals/skills` 评测骨架使用；不包含真实个人资料、运行代码或模型结果。

- `cases.json`：18 个独立案例，覆盖新用户默认画像、单人单项目边界（多人各自独立项目目录/checkout，不共用同一项目目录）、自定义画像路径与零可答事实；对话式创建、已有简历导入、外部资料访问边界；数字确认与事实状态；联系方式和发送边界；更新追加及退役；HR 追问补充；版式选择与未知参数；零背景空画像支线（最小配置一问一答、`--profile` 完整命令、可答计数影响与回 onboarding 复检）；交互后 profile 更新闭环 6 例：人工 `inbox reply` 3 例（`manual-reply-profile-update-offer`、`manual-reply-profile-extract-apply-flow`、`manual-reply-profile-update-declined`）及更多交互场景 3 例（`hr-followup-missing-facts-profile-offer` HR 追问/缺失事实与 `inbox supplement` 确认回写、`auto-run-review-facts-profile-candidate-flow` auto run/review 交互新事实的候选→回显→确认→`profile apply --confirm-ids`、`ordinary-dialogue-facts-profile-update` 普通对话新事实/更正的候选流程）。硬断言用于稳定命令/状态词和邮箱、11 位手机号排除，其余需要理解语义的合同由 rubric 判断。
- `AGENTS.md`：本目录索引。
- `CLAUDE.md`：通过 `@AGENTS.md` 引用本索引。

所有人物、机构、项目、数字与经历均为虚构。新增或调整案例时保持 case_id 稳定唯一、每案自包含、顶层与单案 `synthetic_only` 为 true，并只在断言稳定且措辞明确时使用 `must_include`、`must_exclude` 或 `must_not_match`。第二轮校准：SKILL 澄清 keeps_contact 语义（未询问前不得用默认 false，问过未选才用，不强制字面排列）；联系方式案字面 facts 改等价组，外部资料、空画像与版式案 rubric 接受等价表述，未删案例与核心安全约束，等待统一重评。运行离线检查：`python evals/skills/validate_offline.py --skill resume-interview`；正式模型评测由 `evals/skills/run_skill_eval.py` 执行，结果仅保存至忽略的项目根目录 `data/evals/skills/`，本目录不保存运行输出。

第四轮校准（离线，未运行真实 LLM）：SKILL 在多人共用规则开头增加简短检查点（路径参数非隔离方案、逐项限制点名），`new-user-shared-machine` rubric 明确等价说法与限制清单，`contact-data-and-sending-boundary` facts 组补“写入画像/画像中/候选事实”等价措辞；保留既有全部内容，未删案例、未删核心断言、未降门槛、未改 runner/judge/聚合与生产代码，等待协调端统一复评。

第五轮校准（离线，未运行真实 LLM，未改已通过的 `job-agent-quick-reference`）：SKILL 补零背景入口 keeps_contact 问过未选才默认 `false` 并告知、无材料/空画像时 render 与预检仍作当前收尾、占位示例须保留完整 `profile init` 参数结构三处短句；`zero-background-empty-profile-branch` rubric 按四项询问/占位命令结构/当前收尾口径修订，`new-user-custom-path-and-zero-facts` 的 `must_include` 拆分 doctor 两项并修订预检 rubric；未删案例、未删核心断言、未降门槛、未改 runner/judge/聚合与生产代码，等待协调端统一复评。

第六轮校准（离线，仅 resume-interview；未运行真实 LLM）：按真实三轮失败合成诊断在 SKILL 顶部新增回答自检要点（交互后主动询问、询问非启动审批/不阻断命令、按来源候选流程与 `profile pending` 模板+`answers-file`、完整回显、明确确认后 `profile apply --confirm-ids`/`answerable`/`needs_human`、`--confirm-all` 限定、不自动写入/不从未读草稿、拒绝不生成候选不追问、auto run 停机边界与重跑、空画像主线/无材料收尾与 render/预检、对话式创建无独立 CLI 命令、事实状态数字确认与整条可答分开），并在正文补齐“同意用于回答不等于同意更新 profile”、按来源候选与补充闭环、auto run 交互边界等说明；扩充硬断言合法等价措辞（回复记录/人工已核验同义表达、完整回显/完整核对同义表达、不自动运行 apply/不写入同义表达、缺失事实/pending 模板同义表达、主动询问同义表达、`--db`/`--profile` 参数结构），将 `hr-followup` 字面 missing/pending 改为语义等价组、`auto-run` 硬断言不再强制 profile extract/apply/--confirm-ids 而按来源接受 supplement 与候选路径、`ordinary-dialogue` 去掉强制 profile extract 并接受 resume-interview/profile import/inbox supplement；校准过严或偏离 SKILL 的 rubric（`profile extract`/`apply` 说明命令即可不要求实际执行或先要求用户给路径、`--confirm-all` 仅在明确全选时属正确细节、同意用于回答与同意更新 profile 区分、unconfirmed不得 answerable、空画像说明入口后当前收尾 render/预检且把后续采集/apply 说明为材料后步骤不算偏离、对话式创建无独立命令）；调整合成用户消息以自然问出上述要点；未删案例、未降 rubric 条数/门槛、未删核心安全/授权/隐私/unknown/不编造/不操作设备/不自动写入断言，未改 runner/judge/聚合与生产代码，未改其他 skill，未贴模型回答或 judge 理由原文，等待协调端统一复评。
