# tests/test_market/ 目录指南

覆盖市场语料、词表、LLM 受限抽取适配器、确定性聚合/报告与 `market analyze` 合成端到端。测试仅使用临时 SQLite、虚构岗位/画像事实和 fake transport，不读取 `data/`、真实画像、JD 或聊天，也不发起真实模型请求。仅需当前 schema 的临时文件库经共享 `tests/support/database.py::initialized_db` 快速初始化，断言仍走真实 CRUD/只读连接。

- `test_corpus.py`：筛选并集、平台/地域/日期范围、去重、短文本计数、样本预检、只读库、缺库不创建及 JSONL 顺序。
- `test_taxonomy.py`：版本加载、别名归一、大小写/空白处理、未知标签和重复/非法输入拒绝。
- `test_extract.py`：受限 JD 抽取的标签/引用/去重校验、稳定 JD 与画像映射缓存键及画像事实映射 ID、别名和强度合并；模型请求只走内存 fake transport。
- `test_aggregate.py`：职位去重计数、share、must/nice、共现、20/100 样本级别阈值、自然月样本门槛和缺口矩阵排序。
- `test_report.py`：市场 0–8 节、绝对计数/占比、固定 2×2、P0/P1/P2 原样、趋势不足、单 JD 模板、表格转义与字节确定性；验证级别/领域表格分段、事实主题与 ID 展示及映射来源标记；另断言 HTML 报告自包含（内联 SVG 图表、无脚本/外链）、标签与建议文本转义及字节确定性，以及交给模型的统计摘要结构、完整页面通过校验与缺节/缺数字/脚本/外链/未闭合的稳定拒绝原因。
- `test_cli_market.py`：临时 SQLite 与 fake transport 的成功、单 JD/样本不足、缺库、抽取失败阈值及低于阈值时的失败披露/成功项计数、画像缺失、忽略路径门槛、产物布局（含 HTML 落盘、`report_html` 字段与 `html_style` 来源）、未传 `--html-style` 时走程序模板且不调用页面模型、`html_brief`/`html_target` 为 null、`--html-style agent` 只写摘要与目标且零页面调用、`--html-style model` 不合格回退、`market html-verify` 通过/缺章节拒绝、stdout 脱敏；验证抽取缓存及画像映射缓存命中、显式刷新、画像内容失效、映射失败不覆盖旧缓存和一次映射重试。
- `test_eval_scoring.py`：市场评测评分纯函数、20 条 JD/6 份画像黄金集 schema、taxonomy 标签、生产管线预期推导、允许值/缺省可选字段/role_family 忽略诊断、正负例与硬/软门槛；标签诊断不含 JD 正文。
- `../testdata/market_corpus_golden.json`：长期保留的纯虚构语料样本。
- `../testdata/market_golden.json`：市场管线评测黄金集，含 20 条纯合成职位要求、6 份纯合成画像和 1 个可由生产聚合函数推导的管线案例。

验证命令：`python -m unittest discover -s tests/test_market -v`。这里只覆盖合成离线逻辑，不代表真实数据库、模型或工作流验收。
