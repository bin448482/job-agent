# market/ 目录指南

## 目录职责

提供 Job Supervisor 样本池市场分析的数据层，包含只读语料、版本化词表与纯函数聚合；LLM 语义抽取由 `llm/market_extract.py` 负责，不生成报告。

## 文件职责

- `__init__.py`：包用途说明。
- `corpus.py`：只读访问既有 SQLite `jobs` 表，按条件筛选、去重、排除短文本，返回统计与 JSONL 文本。
- `taxonomy.py`：读取版本化 taxonomy JSON，验证标签/别名唯一性，并执行大小写与空白归一。
- `aggregate.py`：纯函数计算岗位标签频率、must/nice、占比、共现、自然月门槛与画像缺口矩阵；不执行 I/O。

## 边界与限制

- 数据库通过 `open_db(initialize=False, create=False)` 打开，并启用 `query_only`；缺失库返回 `database_unavailable`，不创建库。
- 时间范围按岗位 `first_seen_at` 过滤；此模块不提供默认时间窗口。
- 单样本 `N=1` 使用 `single` 预检状态；空样本及 `2..19` 为 `insufficient`，`N>=20` 为 `ok`。
- taxonomy v0 是通用种子词表，尚待用户确认；别名只按字面归一，不做语义合并。
- 聚合只消费程序已校验的抽取对象；需求级别使用 `max(5, ceil(0.15N))` / `max(3, ceil(0.08N))`，趋势默认至少 3 个自然月、每月 20 个职位、每标签每月 5 次。
- 聚合函数不访问数据库、文件、网络或模型；本目录不含报告或 CLI，也不构成真实样本池验收。

## 验证

在仓库根目录运行 `python -m unittest discover -s tests/test_market -v`，以及 `python -c "import market.aggregate, llm.market_extract"`。
