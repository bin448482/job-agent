# scripts/ 目录指南

## 目录职责

提供项目工具脚本和配置，不作为运行时模块。支持数据库初始化、数据迁移、开发工具等一次性或管理员级操作。

## 当前结构

- `cleanup_schema.py`：冗余表/列及依赖视图清理；默认只读预演，`--apply` 先备份，在单一显式事务中删除既定冗余对象并逐条执行 schema 重建视图，失败会回滚清理与视图变更。
- `_db_defaults.py`：三个数据库脚本共享的默认库路径解析 `default_db_path()`，读取 `.env` 的 `DB_PATH`，异常时回退 `data/job_agent.sqlite3`。
- `skills/`、`.claude/skills/`、`.agents/skills/`：根 `skills/` 是唯一 skill 源目录；`.claude/skills/` 与 `.agents/skills/` 是同步镜像，含 skill 副本、顶层 `AGENTS.md` 和 `index.json`。
- `init_database.py`：数据库初始化脚本，通过 `database.queries.SCHEMA_PATH` 读取运行时的 `database/schema.sql`，创建表、索引和视图。`validate_schema` 供 doctor 以只读连接核对所需表、列、显式索引、视图及未读工作流的 capture 主体约束。
- `migrate_database.py`：一次性迁移工具，默认只读预演；`--apply` 先通过 SQLite backup API 创建含 WAL 已提交页的一致整库快照，再检查完整性基线；随后在单一事务内移除旧会话唯一约束、下线 pending 视图、改名 `run_detail`、重建 `workflow_decisions`（主体键/授权来源）与 `jobs`（移除三列死列），并回填遗留 `unread-` 主体键、检测并重建会话身份表达式索引；主体键计数与更新均按目标主体类型和键比较，已回填目标即使自身以 `unread-` 开头也不会重复计数或更新。恢复索引/当前视图，并规范时间、消息键和 BOSS 身份、合并重复会话、回填计数；提交前校验完整性与外键，事务失败整体回滚，完成后校验 schema。主体键预演仅统计 checkpoint、visual 与 unresolved 待回填行，不把授权来源分类计数作为变更；已迁移且无其它迁移项时返回 `no_op`，不重复备份。
- `prune_checkpoints.py`：回收已关闭 operation 的 LangGraph 检查点线程，默认只读预演；`--apply` 先备份检查点库，只删除 `final_status` 非空的线程，暂停/未结束线程保留；`--vacuum` 可选收缩文件。
- `sync_skills.py`：skill 同步脚本，将 skills/ 中的 skill 源文件同步到 .claude/skills/ 和 .agents/skills/；生成 index.json。`--check` 只读比较 skills/ 与 .claude/skills/、.agents/skills/ 的文件列表和内容哈希，输出缺失、多余或内容不一致文件，有差异非零退出且不写任何文件；CI lint job 也在 Ruff 之后执行 `python scripts/sync_skills.py --check` 固化三副本一致（仅标准库，不写文件）。
- `replay_gate.py`：运行回放测试子集或全量测试，并支持按暂存文件筛选提交前门禁。
- `check_public_privacy.py`：公开隐私 lint；检查 tracked/staged 路径禁止项与 `.gitignore` 覆盖，可选 `--preferences-file`/`--profile` 扫描本机偏好真实值是否出现在公开文本，只输出路径/字段/规则不输出值；接入 `test_gate.py` 与 CI。
- `check_local_preferences.py`：本机偏好校验入口；支持 `--file data/preferences.json` 与 `--profile llm/profile/profile.local.json`（可同时校验合并前两者，profile 顶层 `preferences: null` 视为未配置、与运行时 `Profile.preferences: HrPreferences | None` 一致），JSON 解析与运行时 `parse_json` 一致（拒绝重复键/NaN/Infinity、限制嵌套深度、不剥离 UTF-8 BOM），只读校验与运行时 `HrPreferences` 一致的 schema/类型/长度数量/归一化重复/空白约束及 Git 忽略/未跟踪状态（仓库内外路径按解析后的真实路径比较，兼容 Windows 8.3 短路径与符号链接别名），stdout 只输出脱敏路径/字段/计数与错误码，不回显真实偏好值。
- `test_gate.py`：skip 清单门禁脚本，使用标准库 `unittest` 一次发现并运行与根 `python -m unittest discover -s tests` 相同的测试集，以自定义结果收集 `executed`/`failed`/`error`/`skipped` 计数及每个跳过测试的 id 与原因，输出简洁汇总和仅含测试 id/原因/计数的清单差异；`--manifest PATH` 要求实际 skip 的 id 与原因都在清单中（未登记 skip 或原因变化非零退出），`--strict-manifest` 进一步要求实际 skip 集合与清单精确相等（缺失、新增或原因变化均失败），非 strict 模式允许本机带 `data/` 语料时实际 skip 少于清单（含 0 skip）；默认清单为 `tests/testdata/expected_skips.json`（仅测试 id 与固定原因，纯合成），CI tests job 使用 strict 模式，不提供环境变量或宽松参数绕过新增 skip。可选 `--timing` 开关在现有结果对象上收集每个测试的完整 ID、方法耗时（`time.perf_counter_ns`）、子测试调用次数（`addSubTest`）与按完整模块路径聚合的模块排名（耗时降序、模块名稳定打破并列），并追加单行紧凑 `timing: {...}` JSON（不含本机路径或原始日志）；关闭时 `timings`/`module_timings` 为空、输出与退出码保持原合同，开启时仍只发现并运行一次测试集。
- `install_git_hooks.py`：安装或移除本地回放 pre-commit 钩子，支持指定 hooks 目录。
- `AGENTS.md`：本目录职责和文件索引。
- `CLAUDE.md`：仅转引本文件。

## 入口与接口

**数据库初始化：**
```bash
python scripts/init_database.py --db <path>
python scripts/init_database.py --help
```
省略 `--db` 时使用 `.env` 的 `DB_PATH`（未配置则为 `data/job_agent.sqlite3`）。

**数据库一次性迁移：**
```bash
python scripts/migrate_database.py                  # 只读预演，输出待改数量
python scripts/migrate_database.py --apply          # 备份后写入
python scripts/migrate_database.py --db <path> --apply
```
`--apply` 前必须确认没有正在运行的工作流；备份文件位于库同目录的 `acceptance/`，失败时整事务回滚。迁移不会改写历史 `graph_action` 的 transitions/inflight。

**检查点回收：**
```bash
python scripts/prune_checkpoints.py                    # 只读预演
python scripts/prune_checkpoints.py --apply            # 备份后回收
python scripts/prune_checkpoints.py --keep-days 7 --apply --vacuum
```
只删除 `operation_records.final_status` 非空的线程；暂停/未结束 operation 的断点保留。未读图在 operation 进入终态后也会自动回收本次线程。

**Skill 同步：**
```bash
python scripts/sync_skills.py sync              # 同步所有 skill 到 .claude 和 .agents
python scripts/sync_skills.py list              # 列出所有 skill
python scripts/sync_skills.py sync-claude NAME  # 仅同步到 .claude
python scripts/sync_skills.py sync-codex NAME   # 仅同步到 .agents
python scripts/sync_skills.py --check           # 只读校验三处副本一致（有差异非零退出）
```

Skill 源文件位于 `skills/` 目录；同步后自动在 `.claude/skills/` 和 `.agents/skills/` 生成副本和 `index.json`。`--check` 仅比较文件列表与内容哈希，不创建目录、不写入或删除文件。

**Skip 清单门禁：**
```bash
python scripts/test_gate.py --manifest tests/testdata/expected_skips.json --strict-manifest -v  # CI 无本机语料口径
python scripts/test_gate.py --manifest tests/testdata/expected_skips.json -v                  # 本地带语料非 strict（允许更少 skip）
python scripts/test_gate.py --manifest tests/testdata/expected_skips.json --timing -q         # 可选追加单行 timing JSON
```
一次运行发现并执行与根 `python -m unittest discover -s tests` 相同测试集，不重复运行第二遍；汇总输出 `executed`/`passed`/`skipped`/`failed`/`errors` 与清单差异（只含测试 id、固定原因和计数）。`--manifest` 下未登记 skip 或原因变化必失败；`--strict-manifest` 还要求实际 skip 集合与清单精确相等（清单项缺失也失败），确保无本机语料的 CI 不会把新增/意外 skip 当通过；非 strict 仅允许实际 skip 少于清单（本机带语料覆盖率更完整），不把 skip 计为通过。`--timing` 默认关闭，不改变上述汇总行或退出码，仅追加单行 `timing: {...}` JSON；开启时仍只运行一次测试集，按每个测试完整 ID 记录 `duration_ns`/`subtests`，模块排名按 `tests.<模块路径>` 完整路径聚合（耗时降序、模块名稳定打破并列）。

**脚本测试：**
```bash
python -m unittest discover -s tests/test_scripts -v
```
当前 `test_scripts/` 共 51 个测试方法：`test_sync_skills.py`（4）覆盖 `sync_skills.py --check` 的一致/差异退出码、差异输出与只读不变性及当前仓库一致性；`test_test_gate.py`（15）纯离线覆盖 skip 清单门禁与可选 `--timing` 合同，不运行全量套件；`test_check_local_preferences.py`（22）用临时 Git 仓库与虚构偏好覆盖独立文件/profile `preferences`/合并校验、`preferences: null` 未配置、重复键/非有限数/BOM/过深嵌套 JSON 拒绝、schema 限制、忽略与未跟踪、缺失与脱敏输出；`test_check_public_privacy.py`（10）覆盖敏感路径、staged 扫描、忽略/本地文件保护、偏好值泄漏检测与 `test_gate`/CLI 接入；均只用临时目录与合成数据。

## 已知限制

脚本仅支持 SQLite；表结构变化仍由人工审核和脚本更新，`migrate_database.py` 只处理已登记的结构与数据迁移，不替代通用迁移框架。初始化是幂等的，重复执行不改变已有数据。第二批迁移只在临时库验证，未操作 `data/` 真实库。

Skill 同步脚本在执行后自动生成 `index.json`，但不追踪文件删除（若删除 skill，需手动删除副本）；`--check` 可发现镜像中的多余文件并报错退出，但同样不会自动删除。

## 同步维护要求

新增脚本时更新本索引及根目录 `AGENTS.md`；数据库 schema 变化时同步更新 database/schema.sql 和初始化脚本；删除脚本时更新本索引。

新增 skill 时：
1. 在 `skills/` 中创建 `.md` 文件（需包含 YAML 前言）
2. 运行 `python scripts/sync_skills.py sync` 自动同步
3. Git 提交 skill 源文件、index.json 和两个 agent 目录下的副本

文件新增、删除、改名、移动或脚本接口/约束变化时同步本索引。原目录说明的替换行仅留本机忽略归档；本文件没有按日期的实施流水可移出。
