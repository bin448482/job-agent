# Doctor 检查与修复设计

本文定义后续 T2 实现 `doctor check`、`doctor fix` 的 T1 范围、检查结果、修复顺序和跨平台行为。

## 基线与假设

本工作树当前只有项目文档，没有任务要求阅读的 `doctor/`、`config/`、`scripts/init_database.py`、`cli/commands/doctor.py` 或 `tests/test_doctor/`。因此不能验证已有 `adb_check` 的行为，也没有可确认的 `database_check` / `workflow_check` 占位实现。以下是按本任务列出的目标整理的设计，不是现有代码的描述。

项目 README 记录目标开发环境为 Python 3.13，ADB 是独立的 Android SDK Platform-Tools。数据库类型、schema 标识、实际 `.env` 键、应用包名、IME 组件和 trace 路径尚未定义；T2 必须从落地的配置与初始化脚本读取这些事实，不能在 doctor 中猜测或复制第二份 schema。

## 检查分类与完整清单

检查应尽可能收集全部结果，不因一个失败就停止后续独立检查。依赖缺失时将下游项标记为 `SKIP` 并说明原因。doctor 检查只读取环境；不得创建 `.env`、目录或数据库，不启动 ADB server，不安装应用、不切换 IME，也不向设备写入数据。

| 顺序 | 分类 / 检查 ID | 检查内容与通过条件 | 失败或跳过时的处理 |
|---|---|---|---|
| 1 | 主机 `host.python` | 报告当前 `sys.executable` 和版本；版本满足项目实际声明的最低版本。当前 README 的基线是 Python 3.13，T2 应确认是否为硬性最低版本。 | 不满足时 `ERROR`；不自动安装或切换 Python。 |
| 2 | 仓库根 `repo.cwd` | 确认运行命令的当前目录与由 CLI 包位置/项目标记解析出的仓库根一致，并报告两个路径。 | 不一致时 `ERROR`，提示切换目录；不要靠 `git` 子进程作为唯一判据。 |
| 3 | 配置 `config.env` | 检查仓库根 `.env` 是否存在、可读、格式可解析，以及配置模块声明的必需键是否齐全；只输出键名和状态，不输出值。 | 缺失、无效或缺键为 `CONFIG_ERROR`；可由 `doctor fix` 仅在文件不存在时生成。 |
| 4 | ADB `adb.binary` | 在 PATH（及配置的 SDK 根目录，如有）定位可执行文件，执行 `adb version` 并解析版本。 | 找不到或版本命令失败为 `ERROR`；不下载、不改 PATH。 |
| 5 | ADB `adb.server` | 判断当前配置的 ADB server endpoint 是否可用；检查不得隐式启动 server。默认 endpoint 的确定方式需与 ADB 环境变量配置一致。 | server 未运行/不可达为 `ERROR`；`doctor fix` 可运行 `adb start-server`。二进制失败则 `SKIP`。 |
| 6 | 设备 `adb.devices` | server 可用时读取设备列表及状态；要求存在且仅有一个可用于当前工作流的 `device` 状态目标。输出数量和状态，不输出序列号。 | 无设备、多个可选设备、`unauthorized` 或 `offline` 均为 `ERROR`，给出对应人工处理提示；server 不可用则 `SKIP`。 |
| 7 | 设备 `adb.app` | 对唯一授权设备只读查询配置指定的应用包是否已安装。 | 未安装为 `ERROR`；没有设备、包名配置缺失时分别 `SKIP` / `CONFIG_ERROR`。不得自动安装。 |
| 8 | 设备 `adb.ime` | 对唯一授权设备只读查询当前默认输入法，并与配置中预期的 IME 组件比较。 | 不匹配为 `ERROR`；不自动启用或切换 IME。没有设备则 `SKIP`。 |
| 9 | 数据库 `database.file` | 从配置解析数据库路径；检查文件存在、是普通文件且可读。若数据库不存在，作为可修复 `ERROR`。 | 不存在时可由 fix 初始化；不可读或路径类型不符为 `ERROR`。 |
| 10 | 数据库 `database.schema` | 通过与 `scripts/init_database.py` 共用的 schema 版本/结构判定，确认现有数据库符合当前 schema；检查不得创建或升级数据库。 | 不兼容为 `ERROR`，不自动重建或迁移。文件不存在则 `SKIP`。 |
| 11 | 数据库 `database.writable` | 检查数据库及其父目录的写权限能力。优先使用只读权限元数据检查；不得在 check 中插入探测记录或创建探测文件。 | 不可写为 `ERROR`；报告路径及系统错误，不改 ACL/权限。权限预检不保证后续写入必然成功。 |
| 12 | Trace `trace.directory` | 检查配置的 trace 目录是否存在、为目录且当前用户具备写权限；check 不创建目录、不写探针文件。 | 不存在或不可写为 `ERROR`；目录缺失可由 fix 创建。 |
| 13 | 冒烟 `smoke.imports` | 导入当前分支实际存在的核心模块（默认 doctor、CLI、device）；配置/数据库模块存在时由调用方追加；导入过程不得连接设备、初始化数据库或写文件。 | 导入异常为 `ERROR`，报告失败模块和异常类型，避免输出密钥或完整配置。 |

应用包名、预期 IME、必需配置键和 schema 判定目前没有定义。T2 应复用配置/数据库模块提供的值；若这些值尚不存在，应将其作为待确认的实现输入，不能用猜测值让检查呈现通过。

## 结果分级与退出码

单项状态为 `PASS`、`WARN`、`ERROR`、`CONFIG_ERROR` 或 `SKIP`。本 T1 清单中的必需条件不满足时使用 `ERROR`；`WARN` 仅用于不阻止 doctor 成功的诊断信息（例如非关键可选组件未配置）。依赖缺失导致无法执行的下游检查使用 `SKIP`，不能误报为通过。

| 退出码 | 含义 | 汇总规则 |
|---|---|---|
| `0` | OK | 无 `ERROR` / `CONFIG_ERROR`；允许存在 `WARN` 或有明确原因的 `SKIP`。 |
| `1` | FAIL | 至少一项 `ERROR`，且没有 `CONFIG_ERROR`。 |
| `2` | CONFIG_ERROR | 至少一项 `CONFIG_ERROR`；与普通错误并存时优先返回 2。 |

`CONFIG_ERROR` 用于 `.env` 缺失、解析失败、必需键缺失或配置值无法解析等输入问题。主机依赖、ADB 状态、设备状态、数据库文件/schema/权限、trace 目录和导入错误属于 `ERROR`。执行 `doctor fix` 后使用同一汇总规则返回码。CLI 命令语法错误由顶层 CLI 的参数解析器处理，不属于一次已执行 doctor 检查的结果。

## 修复策略与执行顺序

`doctor fix` 只执行下面列明的本地初始化步骤和 ADB server 启动，不自动安装 Python/ADB、修改 PATH、修复设备授权、安装应用、切换 IME、变更系统权限、重建数据库或删除用户数据。每步幂等；每步记录 `changed`、`already_satisfied` 或失败结果。失败时停止后续有依赖的步骤，保留此前成功结果，再运行一次只读 check 汇总最终状态。

```mermaid
flowchart TD
    A[检查 Python 与仓库根] --> B[读取配置]
    B --> C{.env 缺失?}
    C -- 是 --> D[仅生成缺失的 .env]
    C -- 否 --> E[保留现有 .env]
    D --> F[创建配置所需目录]
    E --> F
    F --> G[数据库初始化]
    G --> H{ADB 已安装且可执行?}
    H -- 是 --> I[启动 ADB server]
    H -- 否 --> J[报告 ADB 修复前置条件失败]
    I --> K[重新执行只读 doctor check]
    J --> K
    G -. 失败时停止依赖步骤 .-> K
```

步骤合同：

1. **生成 `.env`**：仅当目标文件不存在时创建；模板/默认值由配置模块定义，不生成虚构凭据。使用同目录临时文件和原子创建/重命名，避免覆盖并发创建的现有文件。文件存在但无效时保留原件并返回 `CONFIG_ERROR`。
2. **创建目录**：依据解析后的配置创建 trace 与数据库父目录；相对路径相对仓库根解析，绝对路径按配置原样解析。已存在目录不改动；同名非目录时报错。
3. **初始化数据库**：调用既有初始化入口；缺失时创建当前 schema。若文件已存在且 schema 有效则不改动；若已有文件损坏或 schema 不兼容则停止并报告，绝不覆盖、清空或自动迁移。若底层为 SQLite，应保证初始化不会半途覆盖现有文件；具体事务/原子发布方式以实际脚本为准。
4. **启动 ADB server**：只在 ADB 可执行且 server 未运行时调用 `adb start-server`；已运行则跳过。启动失败为 `ERROR`，不终止用户已有 server，也不调用 `adb kill-server`。
5. **复查**：无论修复是否全部成功，都执行只读检查以给出最终状态；修复失败本身保留在输出中，避免复查掩盖失败。

回滚采用补偿而非盲目撤销：失败时不删除新生成的 `.env`、目录或数据库，不恢复/删除已有文件，不停止已启动的 ADB server。它们是可重试的、可能被用户立即使用的状态；输出准确说明本次已完成的步骤及剩余问题。数据库初始化若在文件创建前失败应清理其自身临时文件；不得清理由用户已有的路径或文件。

## CLI 结构与输出合同

| 命令 | 行为 |
|---|---|
| `doctor check` | 按清单运行只读检查，输出人类可读的分组结果和末尾汇总。 |
| `doctor fix` | 按修复顺序执行可修复步骤，再运行一次 check；输出每步是否变更及最终检查结果。 |
| `doctor check --json` | 运行同一套只读检查，在 stdout 输出一个 JSON 文档，不夹杂进度文本；退出码与人类可读模式一致。 |

JSON 顶层建议固定为 `schema_version`、`command`、`status`、`exit_code`、`project_root`、`platform`、`checks`。每条 check 包含稳定的 `id`、`category`、`status`、简短 `summary`、可选 `remediation`。路径可输出以便用户定位；不得输出 `.env` 值、设备序列号或完整环境变量。JSON 与文本输出必须来自同一结果对象，避免状态/退出码不一致。`doctor fix --json` 不在本次 T1 范围内。

## Windows、Linux、macOS 差异

| 事项 | Windows | Linux | macOS |
|---|---|---|---|
| 路径与文件系统 | 使用 `pathlib` / 当前平台路径规则；通常大小写不敏感；检查 ACL 与父目录权限，不能只依赖 Unix mode bits。 | POSIX 路径且通常大小写敏感；文件与父目录需分别检查读写/执行权限。 | POSIX 路径且默认卷通常大小写不敏感，但不能假设；按实际文件系统行为处理。 |
| Python / ADB 可执行文件 | Python 进程路径通常为 `python.exe`；PATH 搜索需兼容 `.exe`。ADB 常见于 Android SDK `platform-tools\adb.exe`。 | 使用当前解释器及 PATH 中的 `adb`；SDK 目录常见于 `$ANDROID_HOME/platform-tools` 或 `~/Android/Sdk/platform-tools`；还需注意 USB udev 规则。 | 使用 PATH 中的 `adb`；SDK 常见于 `~/Library/Android/sdk/platform-tools`；从 GUI 启动时 PATH 可能不同于终端。 |
| 进程调用 | 用参数数组执行，不拼接 PowerShell/cmd 命令字符串；使用当前 Python 解释器。 | 用参数数组执行，尊重 executable bit 和信号/超时语义。 | 与 Linux 一样使用参数数组；注意继承 GUI/终端环境变量的差异。 |
| ADB / 设备连接提示 | USB 设备可能需要厂商驱动；`unauthorized` 仍由设备端确认。 | USB 设备可能需要 udev 规则/用户组；不自动修改系统规则。 | 通常无需单独 USB 驱动；`unauthorized` 仍由设备端确认。 |
| 配置与目录权限 | 报告拒绝访问和 ACL 相关系统错误，不自动提权。 | 报告属主/权限导致的拒绝访问，不自动 `chmod` / `chown`。 | 报告 POSIX 权限或系统隐私授权造成的拒绝，不自动修改权限。 |

ADB 应优先从 PATH 查找，并按项目现有配置支持的 SDK 根目录补充查找；doctor 只报告如何安装/配置，不自动下载工具或永久修改 shell 配置。跨平台测试使用 mock 子进程和临时目录，不需要连接真实设备。

## T2 实现前待核实项

- 将本设计映射到实际模块：`adb_check` 的现有输出/调用约定，以及 database/workflow 占位是否存在。
- 确认 Python 最低版本、配置必需键及 `.env` 模板的正式来源。
- 确认数据库实现、路径、schema 版本识别和初始化幂等性。
- 确认应用包名和 IME 组件来源，以及无设备/多设备状态是否与正式工作流一致。
- 确认 CLI 框架现有参数解析、日志输出和测试入口，并据此更新 `tests/test_doctor/`。

以上未核实项不会阻止以本文件作为 T2 设计基线；实现遇到与实际模块接口冲突时，应先记录差异并更新本设计，再按仓库规则同步文档索引。
