# 工作流测试目录索引

本目录通过 Python 标准库 unittest 验证 workflows 模块的入口、决定校验、授权、审计与错误处理。

- `test_workflows.py`：工作流调用、同步/异步执行、授权及审计失败场景。
- `CLAUDE.md`：转引本目录指南。

新增、删除或改名测试文件时，同步更新本索引。运行命令：`python -m unittest discover -s tests/test_workflows -v`。

2026-12-11 更新 `test_workflows.py`：新增受限设备恢复白名单接受/拒绝覆盖，以及 unknown 动作 Inbox 待办按动作类型幂等复用回归；当前方法计数以 unittest 输出为准。

2026-12-10 更新 `test_workflows.py`：披露 unknown 按 not_disclosed 的合成决策、已读目标引用加载与目标图路由、附件/联系方式固定确认触发条件均有回归覆盖；新增测试方法 5 个。未读批量原有图路径测试继续保留。
