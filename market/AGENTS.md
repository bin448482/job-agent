# market/ 目录指南

## 目录职责

提供 Job Supervisor 样本池市场分析的数据与报告层，包含只读语料、版本化词表、纯函数聚合和确定性 Markdown 渲染；正式 CLI 编排位于 `cli/commands/market.py`，LLM 语义抽取由 `llm/market_extract.py` 负责。

## 文件职责

- `__init__.py`：包用途说明。
- `corpus.py`：只读访问既有 SQLite `jobs` 表，按条件筛选、去重、排除短文本，返回统计与 JSONL 文本。
- `taxonomy.py`：读取版本化 taxonomy JSON，验证标签/别名唯一性，并执行大小写与空白归一。
- `aggregate.py`：纯函数计算岗位标签频率、must/nice、占比、共现、自然月门槛与画像缺口矩阵；不执行 I/O。
- `report.py`：纯函数渲染市场及单 JD Markdown 报告，不访问文件、模型或数据库。
- CLI JD 抽取缓存由 `cli/commands/market.py` 在抽取循环结束后原子写入；画像映射按 profile revision、taxonomy 版本和六个事实字段内容寻址，缓存为 `data/market/cache/profile_tags.jsonl`，读取时坏行/非法映射视为未命中，成功后立即原子写入。`--refresh-extractions` 与 `--refresh-profile-map` 相互独立；映射对无效映射和可恢复 LLM 请求错误最多重试一次，失败不覆盖旧映射缓存。
- 市场报告将级别与领域分为独立 Markdown 表；简历调整方向可显示程序已有的事实主题和 `fact_id`，缺主题时只显示 ID。

## 边界与限制

- 数据库通过 `open_db(initialize=False, create=False)` 打开，并启用 `query_only`；缺失库返回 `database_unavailable`，不创建库。
- 时间范围按岗位 `first_seen_at` 过滤；此模块不提供默认时间窗口。
- 单样本 `N=1` 使用 `single` 预检状态；空样本及 `2..19` 为 `insufficient`，`N>=20` 为 `ok`。
- taxonomy v0 是通用种子词表，尚待用户确认；别名只按字面归一，不做语义合并。
- 聚合只消费程序已校验的抽取对象；需求级别使用 `max(5, ceil(0.15N))` / `max(3, ceil(0.08N))`，趋势默认至少 3 个自然月、每月 20 个职位、每标签每月 5 次。
- 报告仅使用传入的语料、聚合统计和事实 ID；第 0 节披露抽取成功/失败数、唯一错误码及占比分母，趋势只计抽取成功岗位；薪资统计未启用时明确标记，不估算。T1–T3 已离线实施，taxonomy v0 待用户确认；不构成真实样本池或实机验收。

## 验证

在仓库根目录运行 `python -m unittest discover -s tests/test_market -v`、`python -c "import market.report, cli.commands.market"` 和 `python -m cli market analyze --help`。CLI 合成端到端使用临时库、画像和 fake transport。
