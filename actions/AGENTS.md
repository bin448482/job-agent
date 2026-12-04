# actions/ 目录指南

## 目录职责

承载各招聘平台的业务动作实现，按平台分包。平台动作复用 `device/` 的设备接口；工作流编排、模型决策和持久化不在本目录。

## 当前结构

- `__init__.py`：声明本包用途，不导出平台实现。
- `boss/`：BOSS 直聘业务动作（B0 导航、B1 职位读取、B3 会话读取）；文件索引见 `boss/AGENTS.md`。
- `AGENTS.md`：本目录职责与索引。
- `CLAUDE.md`：仅通过 `@AGENTS.md` 引用本指南。

## 入口与接口

平台包各自定义对外 facade，本目录不提供跨平台的统一 Protocol 或工厂。BOSS 的公共入口是 `actions.boss.BossActions(device)`，签名与限制见 `boss/AGENTS.md`。

## 已知限制

猎聘尚未实现；只有真实开始实现猎聘时才创建 `liepin/` 和对应指南，不预建空占位。`workflows/` 目前使用自身 `ActionFactory` 注入动作，尚未与本包对接，两侧接口在真实集成时再核对。

## 验证方式

在仓库根目录运行 `python -m unittest discover -s tests -v`。

## 同步维护要求

新增、删除、改名或移动本目录文件及平台子包时，同步更新本文件、对应平台 `AGENTS.md` 与根目录 `AGENTS.md` 索引。
