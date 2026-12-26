# job-agent 回放语料库

回放语料库把本机采集的 Android XML、PNG 和前台信息整理为 catalog，供解析器、只读设备替身和少量合成工作流预演使用。它是确定性验收门禁的页面解析/回放层，帮助贡献者在没有手机的情况下复现页面解析回归；回放结果不冒称为“真机通过”，也不替代直连手机的设备层测试。当前状态（2026-12-25）：`tests/replay/test_candidates_replay.py` 的 dialog 严格帧用例已补充自包含合成严格 dialog 夹具（`DialogCandidateReplayTests`），无本机严格 dialog 帧时也自包含执行，不再 skip；`--full` 与根 `unittest discover -s tests` 同入口，当前基线 1186 收集，本机带 `data/` 语料时 skipped=0、failed=0、result=passed、coverage=complete（本工作树无本机语料 47 skip）。新克隆/CI 缺语料时依赖本机语料的 corpus 用例仍会显式 skip（环境边界，不是本机门禁 skip；跳过不代表覆盖通过）；真实时序与发送/删除边界见下。修正记录见 [剩余验收任务实施计划](job-agent_剩余验收任务_实施计划.md)。

```mermaid
flowchart TD
    CAPTURE["本机采集：XML、PNG 与可用前台/尺寸元数据"] --> BUILD["build_catalog：配对并生成 catalog"]
    BUILD --> LABEL["读取现有标签；可选运行维护预筛"]
    LABEL --> CHECK{"语料、catalog 与所需帧可用？"}
    CHECK -->|"否"| SKIP["相关语料用例显式 skip"]
    CHECK -->|"是"| MODE{"回归类型"}
    MODE -->|"本机采集帧"| ASSERT["ReplayDevice 读取与结构断言"]
    MODE -->|"合成场景"| GRAPH["临时库与合成帧的工作流预演"]
    ASSERT --> GATE["回放门禁汇总通过、失败或 skip"]
    GRAPH --> GATE
    LOCAL["语料与 catalog 留在 gitignored 本机目录"] -. "不提交" .- CAPTURE
    BOUNDARY["回放断言不访问设备、网络或真实模型"] -. "边界" .- GATE
    VIRTUAL["虚拟转移只改变内存帧，不证明真实页面时序"] -. "限制" .- GRAPH
```

## 语料位置与隐私

真实帧和 catalog 只放在本机忽略目录（通常是 `data/acceptance/` 与 `data/analysis/replay/`），不进入 Git。新克隆或新 worktree 没有语料时，依赖本机语料的测试会显式 `skip`；缺文件、catalog 损坏或帧无法配对也会 `skip`，不能把 skip 当作覆盖通过。测试不会读取真实画像、凭据或正式业务库。

## 当前可用范围

- 单帧回放覆盖页面识别、职位列表/详情、会话列表/聊天结构，以及筛选、恢复和清理候选的 XML 解析。
- 只读 `ReplayDevice` 覆盖设备读取动作；默认拒绝设备写操作，不启动 ADB 子进程、不联网、不调用真实模型。
- 序列回放使用显式 JSON 转移表。只有测试明确启用 `allow_virtual_transitions=True` 且命中已校验的转移时，内存帧才会推进；未命中会报错且不推进。
- 未读图的 target、批量筛选/扫描、回复顺序、顶部动作和拒绝删除等场景有合成预演。合成帧不证明真实发送、删除或连续页面时序。

标签预筛可由维护流程单独运行，可能调用配置的模型；回放断言本身不调用真实模型。虚拟转移仅在测试显式启用后可用。语料用例因缺少或无法验证所需本机文件而 `skip` 时，门禁会单独报告 skip，不能视作通过。

静态帧不包含动画、等待、输入法状态和真实副作用；九宫格点击签名也无法区分同一屏幕区域内的不同控件。连续真机序列不足时，不应把虚拟转移当作真实时序证据。

## 常用命令

在仓库根目录执行：

```powershell
# 从本机取证构建或刷新 catalog（只读扫描语料目录）
python -m tests.replay.build_catalog

# 运行回放门禁；--staged 供提交前检查，--full 运行完整回放集
python scripts/replay_gate.py --staged
python scripts/replay_gate.py --full

# 运行自包含的 catalog、序列和虚拟设备检查
python -m unittest tests.replay.test_catalog -v
python -m unittest tests.replay.test_device_replay -v

# 运行未读图的合成回放
python -m unittest tests.replay.test_unread_graph_replay -v
```

若要使用视觉预筛或导出人工抽检清单，先确认本机语料、`.env` 和数据流授权，再按 `tests/replay/prescreen.py --help` 选择 `--write-audit-sheet`、`--limit` 或审计升格命令。预筛只生成页面类别标签；严格标签仍需结构标签、代码分类和人工抽检一致，不能把模型输出当作正文、身份或未读状态的金标准。

## 断言和缺失数据规则

catalog 记录 producer、帧配对状态、页面类别、标签置信度和可选设备元数据。断言应区分：

- `confirmed` 或完成审计的 `llm_screened` 才能用于严格页面期望；`inferred` 只适合宽松结构检查。
- 缺少前台、尺寸、配对文件或必要页面域时，测试应报告明确 `skip` 或只做可证明的部分断言，不猜测文件配对和屏幕尺寸。
- 回放测试应拦截并确认没有 ADB、网络、真实 LLM 或正式业务库写入；业务库和 checkpoint 只能使用临时目录。

## 维护边界

回放代码位于 `tests/replay/`，其目录说明记录 catalog、ReplayDevice、序列和测试入口。新增或改名时应同步维护该目录索引和对应测试。回放语料的访问、标注和生成属于本机维护流程，不应把真实截图、XML、日志或绝对路径加入提交。
