# boss/ 目录指南

## 目录职责

承载 BOSS 第二层业务动作；复用绑定的 `device` 公共接口，不实现任意 ADB、工作流引擎、模型决策或持久化业务库。

## 当前结构

- `__init__.py`：导出 B0 facade、PageState、页面/来源/目标枚举及结构化错误。
- `types.py`：定义 B0/B1/B3 共用的页面状态与动作错误基础合同。
- `actions.py`：薄 `BossActions` facade；统一分配 BOSS operation ID 和 trace，公开 B0 动作签名。
- `navigation.py`：页面识别和共享导航 helper，接收统一截止时间与父 operation ID；基线阶段只有 `inspect_page` 可执行，其余 helper 明确报告未实现。
- `AGENTS.md`：本目录职责与文件索引。
- `CLAUDE.md`：仅通过 `@AGENTS.md` 引用本指南。

## 公共合同

`BossActions(device)` 接受已绑定设备。公开签名为 `inspect_page(*, timeout_s=10.0) -> PageState`、`enter_app(*, timeout_s=10.0) -> PageState`、`open_messages(*, timeout_s=10.0) -> PageState`、`open_jobs(source, *, timeout_s=10.0) -> PageState`、`return_to(target, *, timeout_s=10.0) -> PageState`。`navigation.py` helper 使用 `deadline` 和 `operation_id` 共享本动作预算并父子关联 trace。`open_jobs` 来源为 `new_notice`、`new_tab`、`recommended`；来源必须返回实际值，不将推荐列表称为新职位。

## 验证方式与限制

根目录运行 `python -m unittest discover -s tests -v`。当前接口基线只对合成 XML 验证页面识别；尚未完成完整 B0 导航，也未操作手机。每次页面动作都须按真实页面重读定位，未知页面及未支持来源不能伪装成功。
