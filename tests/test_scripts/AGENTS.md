# tests/test_scripts/ 目录指南

## 目录职责

验证 `scripts/` 下项目工具脚本的离线行为；只使用临时目录与纯合成数据，不读取真实用户数据、不操作设备或模型。

## 当前结构

- `test_sync_skills.py`：验证 `scripts/sync_skills.py --check` 的只读三副本一致性检查，覆盖一致/不一致场景的退出码、差异/缺失/多余输出、运行前后文件内容与目录列表不变、镜像缺失时不创建目录，以及当前仓库 `--check` 通过；使用临时目录与合成文件。
- `test_test_gate.py`：纯离线验证 `scripts/test_gate.py` 的 skip 清单加载与比较逻辑（15 方法）：允许非 strict 实际 skip 为清单子集（含 0 skip）、strict 要求精确相等、未登记 skip 与原因变化在两种模式均失败、清单重复 id/实际重复 skip、清单缺失/非 UTF-8/无效 JSON/非合规结构拒绝，以及仓库 `tests/testdata/expected_skips.json` 可加载；另覆盖可选 `--timing` 关闭时无统计且输出/退出合同不变、开启后完整测试 ID/整数耗时/子测试次数、完整模块路径区分同名文件与稳定排序、失败/错误/skip 仍计入结果、strict/subset 判定与默认一致以及单行可解析且无本机路径的计时 JSON；不递归运行全量套件、不读真实语料或网络，仅使用临时目录与合成测试 id/原因或临时合成测试包。
- `AGENTS.md`：本目录职责、文件索引与验证入口。
- `CLAUDE.md`：仅转引本文件。

## 验证方式

在仓库根运行 `python -m unittest discover -s tests/test_scripts -v`（或根全量入口）。`test_test_gate.py` 无 skip；纯合成离线检查不代表实机或真实数据验收。
