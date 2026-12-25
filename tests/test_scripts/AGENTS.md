# tests/test_scripts/ 目录指南

## 目录职责

验证 `scripts/` 下项目工具脚本的离线行为；只使用临时目录与纯合成数据，不读取真实用户数据、不操作设备或模型。

## 当前结构

- `test_sync_skills.py`：验证 `scripts/sync_skills.py --check` 的只读三副本一致性检查，覆盖一致/不一致场景的退出码、差异/缺失/多余输出、运行前后文件内容与目录列表不变、镜像缺失时不创建目录，以及当前仓库 `--check` 通过；使用临时目录与合成文件。
- `AGENTS.md`：本目录职责、文件索引与验证入口。
- `CLAUDE.md`：仅转引本文件。

## 验证方式

在仓库根运行 `python -m unittest discover -s tests/test_scripts -v`。纯合成离线检查不代表实机或真实数据验收。
