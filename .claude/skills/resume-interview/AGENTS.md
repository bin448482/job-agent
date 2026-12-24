# resume-interview/ 目录索引

本目录保存简历三入口访谈与本机画像沉淀 skill，不包含运行代码或真实个人资料。

- `SKILL.md`：新用户引导（画像路径与最小业务配置、即使资料暂缺也要完整说明从初始化到预检的链路）、顶部回答自检要点（交互后主动询问是否更新 profile、询问非启动审批/不阻断已下达命令、按来源候选流程 `profile extract`/`inbox supplement`/`profile pending` 模板+`answers-file`/`resume-interview`/`profile import`、完整回显、明确确认后 `profile apply --confirm-ids` 写入 answerable、未选中 needs_human、`--confirm-all` 仅明确全选、不自动写入/不从未读草稿生成候选、拒绝不生成候选且不反复追问；auto run 停机交互边界与重跑；空画像/无材料按主线说明入口并收尾 render/预检、对话式创建无独立 CLI 命令；事实状态数字确认与整条可答分开）、零背景空画像支线（可照抄一问一答：问清配置→init→render/预检说明可答计数影响→以后补资料，不得伪造候选，完成后回 `job-agent-onboarding` 复检）、内部校验文件只作 agent 依据用户面给白话路径、三入口确认与画像沉淀、canonical ResumeData JSON 更新/追加、HR 追问补充闭环（`profile pending` 汇总 + 既有 `inbox supplement` 回写；用户已明确同意用于回答/`confirmed:true` 或明确要求补进画像即构成写回授权，直接写回，不再重复询问是否更新 profile；仅提供答案/新事实且尚未明确同意沉淀或用于回答时才先主动询问）、交互后主动询问是否沉淀进 profile（`inbox reply` 人工回复、HR 追问/缺失事实与 `inbox supplement`、`auto run` 审核项交互、Inbox 待办处理、普通对话事实补充/更正；`profile extract`/`inbox supplement` 生成待确认候选并完整回显→用户明确确认→`profile apply --confirm-ids` 写入 `answerable`；拒绝则 profile 保持不变且不反复追问；不自动 apply、不把抽取结果当已确认事实、不从未读模型草稿生成候选）、中文写作方法论（亮点/自我介绍、四行 STAR、JD 选材、证据归属、BOSS 可选交付）、default/timeline/modern 版式合同与 vendor 只读参考；交付自检及 JSON/HTML 本机路径约定。落盘与渲染的 canonical 入口为 `profile import/apply/render` CLI，底层仍是 `apply_resume_data`/`render_resume_html`。
- `references/sources.md`：外部 skill 的可用性、MIT 中文方法来源（OfferHunter / LLMInternSkill）、内置中文样式与 vendor 取舍、不采用 LaTeX 的原因及使用边界，不是执行授权。
- `references/vendor/AGENTS.md`：第三方参考包索引与许可/脱敏说明。
- `references/vendor/offer-toolkit/`：`yanliudesign/offer-toolkit-skill` 的 `resume-skill` 副本（MIT），含 12 套 HTML 模板、schema、prompts 与写作指南；只读参考，不写入画像。
- `AGENTS.md`：本目录内容索引。
- `CLAUDE.md`：仅通过 `@AGENTS.md` 引用本索引。

目录内容变动时同步维护此索引。修改源 skill 后在仓库根运行 `python scripts/sync_skills.py sync`；脚本复制整个目录（含索引、转引、references 与 vendor），更新两个运行时副本与三处 `index.json`，应核对副本文件一致。画像字段以仓库根的 `llm/schemas.py` 为准；真实画像、导入资料与成品只能保存在本机忽略位置。`tests/test_llm_resume_html.py` 的 `ResumeSkillAssetTests` 校验本 skill 引用的路径、12 套模板与成品目录约定；本目录不据文档同步宣称业务流程已通过实机验收。
