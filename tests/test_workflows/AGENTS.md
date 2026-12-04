# 工作流测试目录索引

本目录通过 Python 标准库 unittest 验证 workflows 模块的入口、决定校验、授权、审计与错误处理。

- `test_workflows.py`：工作流调用、同步/异步执行、授权及审计失败场景。
- `CLAUDE.md`：转引本目录指南。

新增、删除或改名测试文件时，同步更新本索引。运行命令：`python -m unittest discover -s tests/test_workflows -v`。
