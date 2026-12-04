# actions/ 目录指南

## 目录职责

承载 BOSS 和猎聘平台的业务动作实现，包括职位操作、HR 沟通、推荐处理等平台特定的接口和逻辑。为工作流提供可调用的业务动作类。

## 当前结构

- `common.py`：平台无关的基类和共享逻辑，定义 `Action` 基类和通用错误类型。
- `boss/`：BOSS 平台特定实现
  - `__init__.py`：BOSS 动作导出
  - `job_actions.py`：职位相关操作（如浏览、筛选、投递）
  - `hr_actions.py`：HR 沟通操作（如发送消息、处理未读）
- `liepin/`：猎聘平台特定实现
  - `__init__.py`：猎聘动作导出
  - `job_actions.py`：职位相关操作
  - `hr_actions.py`：HR 沟通操作
- `__init__.py`：公共导出，暴露平台特定动作类。
- `AGENTS.md`：本目录职责和文件索引。
- `CLAUDE.md`：仅转引本文件。

## 入口与接口

从 `actions.boss` 或 `actions.liepin` 导入动作类；调用方通过工作流传入平台标识和参数。暂不提供平台无关接口，各平台动作独立实现。

## 验证方式

在仓库根目录运行 `python -m unittest discover -s tests/test_actions -v`。

## 已知限制

D0 仅提供设备接口，D1–D4 业务动作尚未实现。BOSS 和猎聘动作实现依赖相应平台的设备端支持。

## 同步维护要求

新增、删除、改名或移动本目录文件或子目录时同步更新本索引及根目录 `AGENTS.md`；平台新增或移除时更新目录结构和本文件。
