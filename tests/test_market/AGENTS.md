# tests/test_market/ 目录指南

覆盖 `market.corpus` 与 `market.taxonomy` 的确定性数据层合同。语料测试使用临时 SQLite 库和完全虚构的岗位；taxonomy 测试使用虚构内存对象或临时 JSON。测试不读取 `data/`、画像、真实 JD 或聊天，也不调用模型。

- `test_corpus.py`：筛选并集、平台/地域/日期范围、去重、短文本计数、样本预检、只读库、缺库不创建及 JSONL 顺序。
- `test_taxonomy.py`：版本加载、别名归一、大小写/空白处理、未知标签和重复/非法输入拒绝。
- `../testdata/market_corpus_golden.json`：长期保留的纯虚构语料样本。

验证命令：`python -m unittest discover -s tests/test_market -v`。这里只覆盖离线确定性逻辑，不代表真实数据库、模型或工作流验收。
