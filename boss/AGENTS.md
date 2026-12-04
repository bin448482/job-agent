# boss/ 目录指南

## 目录职责

承载 BOSS 第二层业务动作；复用绑定的 `device` 公共接口，不实现任意 ADB、工作流引擎、模型决策或持久化业务库。

## 当前结构

- `__init__.py`：导出 B0 facade、PageState、页面/来源/目标枚举及结构化错误。
- `types.py`：定义 B0/B1/B3 共用的页面状态与动作错误基础合同。
- `actions.py`：薄 `BossActions` facade；统一分配 BOSS operation ID 和 trace，公开 B0 动作签名。
- `navigation.py`：保守页面识别、按当前 XML 定位列表入口、共享截止时间与 trace 父子关联；只支持 B0 已验证过合成数据的分支。
- `AGENTS.md`：本目录职责与文件索引。
- `CLAUDE.md`：仅通过 `@AGENTS.md` 引用本指南。

## 公共合同

`BossActions(device)` 接受已绑定的 `AndroidAdbDevice`。公开签名为 `inspect_page(*, timeout_s) -> PageState`、`enter_app(*, timeout_s) -> PageState`、`open_messages(*, timeout_s) -> PageState`、`open_jobs(source, *, timeout_s) -> PageState`、`return_to(target, *, timeout_s) -> PageState`；调用方提供每次动作共享的总预算，不假设未经实测的固定时长。`navigation.py` helper 使用 `deadline` 和 `operation_id` 共享本动作预算并父子关联 trace。`open_jobs` 来源为 `new_notice`、`new_tab`、`recommended`；来源必须返回实际值，不将推荐列表称为新职位。

## 验证方式与限制

根目录运行 `python -m unittest discover -s tests -v`。B0 通过 14 个测试方法、25 个合成行为场景；未操作手机，当前 BOSS 版本页面标记、坐标入口和导航效果仍待实机核验。只支持 `recommended` 职位来源；`new_notice` 和 `new_tab` 显式抛出 reason=`source_unverified`。每次页面变化后重读并定位，不重发动作；未知页面和入口歧义均明确失败。
