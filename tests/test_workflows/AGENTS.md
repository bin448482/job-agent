# 工作流测试目录索引

本目录通过 Python 标准库 unittest 验证 workflows 模块的入口、决定校验、授权、审计与错误处理。

- `test_workflows.py`：工作流调用、同步/异步执行、授权及审计失败场景。
- `CLAUDE.md`：转引本目录指南。

新增、删除或改名测试文件时，同步更新本索引。运行命令：`python -m unittest discover -s tests/test_workflows -v`。

2026-12-10 更新 `test_workflows.py` 的会话键既有场景：公司+联系人重复复用；缺公司时联系人+列表预览哈希重复复用，预览变化与联系人变化分开；已保存键续接和消息证据冲突验证继续保留。替换图状态 fixture 中淘汰的会话 `stable_id`。未新增测试方法，本轮未运行测试。
