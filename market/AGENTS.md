# market/ 目录指南

## 目录职责

提供 Job Supervisor 样本池市场分析的确定性数据层；本阶段只负责只读语料选择、预检、JSONL 序列化和受控标签归一，不调用模型、不聚合统计、不生成报告。

## 文件职责

- `__init__.py`：包用途说明。
- `corpus.py`：只读访问既有 SQLite `jobs` 表，按条件筛选、去重、排除短文本，返回统计与 JSONL 文本。
- `taxonomy.py`：读取版本化 taxonomy JSON，验证标签/别名唯一性，并执行大小写与空白归一。

## 边界与限制

- 数据库通过 `open_db(initialize=False, create=False)` 打开，并启用 `query_only`；缺失库返回 `database_unavailable`，不创建库。
- 时间范围按岗位 `first_seen_at` 过滤；此模块不提供默认时间窗口。
- 单样本 `N=1` 使用 `single` 预检状态；空样本及 `2..19` 为 `insufficient`，`N>=20` 为 `ok`。
- taxonomy v0 是通用种子词表，尚待用户确认；别名只按字面归一，不做语义合并。
- 当前不覆盖聚合、LLM 抽取、报告或 CLI，也不构成真实样本池或实机验收。

## 验证

在仓库根目录运行 `python -m unittest discover -s tests/test_market -v`，以及 `python -c "import market.corpus, market.taxonomy"`。
