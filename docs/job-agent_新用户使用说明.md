# job-agent 新用户使用说明

面向第一次使用 job-agent、没有任何项目背景的读者。本文按顺序带你完成：

**准备环境 → 连接手机 → 只读体检 → 运行第一条工作流 → 看懂输出 / 待办 / 异常 → 找到更深入的文档**

本文是人工操作手册；[新用户引导说明](job-agent_新用户引导_说明.md) 说明 agent / bot 首次接触时的引导语义与默认策略，[README](../README.md) 是项目总览与命令速查。文中示例均为虚构内容，`SERIAL` 是手机序列号的占位符；真实画像、聊天、截图、密钥和 `data/` 只留在你的本机。

> **开始前先记住两条边界**
>
> 1. 下面带“真实副作用”的命令会真的操作你连着的手机：可能发送消息、发简历、交换联系方式或删除手机会话。运行前先看第 4 步的入口说明。
> 2. 核心流程已有真机现场运行记录，同时仍有部分边界和异常情形待确定性验收覆盖。验收通过以确定性验收门禁为准（工作流合同测试、固定页面回放、直连手机设备层测试与离线合成黄金集）；真实 BOSS 手机运行只作现场观察、发布冒烟或问题发现，不作为验收通过必要条件，也不把离线/合成结果冒称为“真机通过”。

## 0. 推荐路线（一页版）

| 步骤 | 做什么 | 需要什么 | 你会看到什么 |
|---|---|---|---|
| 1 | 准备 Python 3.13 虚拟环境、依赖、ADB 和 `.env` | 你的电脑 | `python -m cli --help` 可用、`adb version` 有版本 |
| 2 | 开启 USB 调试并连接安卓手机，安装 ADBKeyBoard 输入法 | 安卓手机、可传数据的 USB 线、ADBKeyBoard APK | `adb devices -l` 中出现一台 `device` |
| 3 | 运行只读体检 | 第 1、2 步 | 每项检查的状态与退出码 |
| 4 | 先选一个安全入口（推荐从只读开始） | 按入口决定 | 单行 JSON 结果或扫描摘要 |
| 5 | 看懂结果、待办、`unknown` 与中断 | 第 4 步的输出 | 下一步该核对、处理还是重跑 |
| 6 | 需要深入某一块时查文档索引 | 本文第 7 步 | 对应实现计划或使用说明 |

第一次使用建议按这个顺序小步走：先只读体检，再选一个入口观察，不要第一次就运行会串行触发多个有副作用入口的 `auto run`。

## 1. 准备环境

### 前置条件

- 已经拿到本仓库（Git 克隆或解压出的目录）。
- 安装了 **Python 3.13**；项目使用 Python 标准库、Pydantic v2、SQLite，依赖在 `.venv` 中隔离安装。
- 电脑端安装 **Android SDK Platform-Tools（包含 ADB 命令）**，并让 `adb` 能在终端中运行（安装方法见下文“电脑端安装 ADB”）。
- 准备一台安卓手机、**支持数据传输**的 USB 线；发送消息还需要在手机上安装 ADBKeyBoard 输入法（见第 2 步）。
- 下面所有命令都在**仓库根目录**执行。

### 电脑端安装 ADB（Android SDK Platform-Tools）

程序通过 Android SDK Platform-Tools 里的 `adb` 操作手机。配置只读取仓库根目录的 `.env` 文件，**不读取系统环境变量**：其中 `ADB_PATH` 默认是 `adb`，也接受本机 `adb` 可执行文件的绝对路径。

- **Windows**：从 Android 开发者官网获取 Android SDK Platform-Tools 压缩包，解压到本机目录，把其中的 `platform-tools` 文件夹加入 `PATH`，然后重开终端运行 `adb version`。如果不想改 `PATH`，更简单的做法是在仓库根目录 `.env` 里把 `ADB_PATH` 设为 `adb.exe` 的绝对路径（下面路径按你的实际解压位置替换）：
  ```dotenv
  ADB_PATH=C:\path\to\platform-tools\adb.exe
  ```
- **Linux / Ubuntu**：可以用系统包 `sudo apt update && sudo apt install adb`，或同样从 Android 开发者官网下载 Platform-Tools 压缩包解压并把 `platform-tools` 加入 `PATH`；也可以在 `.env` 把 `ADB_PATH` 设为绝对路径，例如（按实际位置替换）：
  ```dotenv
  ADB_PATH=/path/to/platform-tools/adb
  ```
- 两平台都用只读的 `adb version` 确认终端能找到 ADB；实际版本号以你安装的 Platform-Tools 输出为准（本文不写死版本号）。如果仍提示 `adb` 不是可识别命令，按下面“常见失败怎么办”处理，并核对 `.env` 的 `ADB_PATH` 是否指向真实文件。

### Windows PowerShell

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
Copy-Item .env.example .env
adb version
python -m cli doctor check
```

### Linux / Ubuntu

```bash
sudo apt update
sudo apt install python3.13 python3.13-venv adb
python3.13 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
cp .env.example .env
adb version
python -m cli doctor check
```

`apt` 示例适用于系统软件源提供这些包的版本；如果发行版仓库没有 Python 3.13，请先按该发行版的文档安装 Python 3.13，再从 `python3.13 -m venv .venv` 开始。

### 配置 `.env`

- 程序只读取仓库根目录的 `.env` 文件，**不读取系统环境变量**。`.env` 已被 `.gitignore` 忽略，禁止提交真实值。
- 从 `.env.example` 复制后按需填。示例中所有键及默认值见 [`.env.example`](../.env.example) 和 [配置指南](../config/AGENTS.md)。
- `ADB_PATH` 默认 `adb`，也可以填本机 ADB 可执行文件的绝对路径；`ADB_KEYBOARD_PACKAGE` 默认 `com.android.adbkeyboard`，是发送消息使用的 ADBKeyBoard 输入法包名（安装与检查见第 2 步）。
- 未读 HR 相关流程需要完整的 `LLM_BASE_URL`、`LLM_MODEL`、`LLM_API_KEY`；`new-jobs` 使用固定招呼、不调用 LLM，因此不需要这些键。
- 不要把真实密钥写进 `.env.example`、文档、聊天或提交记录。

### 预期结果

- `python --version` 显示 `Python 3.13.x`。
- `python -m cli --help` 列出 `doctor`、`query`、`inbox`、`profile`、`market`、`auto`、`workflow`。
- `adb version` 能输出版本信息。
- `.env` 位于仓库根目录。
- `python -m cli doctor check` 能运行并输出体检结果（详细读法见第 3 步）。

### 常见失败怎么办

| 现象 | 常见原因 | 处理 |
|---|---|---|
| `python` 版本不是 3.13 或找不到 | 系统有多版本 Python 或未安装 3.13 | Windows 用 `py -3.13`；Linux 用 `python3.13`；都从仓库根目录运行 |
| `No module named cli` | 不在仓库根目录，或 `.venv` 没激活 | 回到仓库根目录并重新激活 `.venv`；若 PowerShell 不允许执行 `Activate.ps1`，可直接用 `.\.venv\Scripts\python.exe -m cli ...` 调用虚拟环境中的解释器 |
| `No module named pydantic` 等依赖缺失 | 依赖没装进当前环境 | 在 `.venv` 中重新运行 `python -m pip install -r requirements.txt` |
| `adb` 不是可识别命令 | Platform-Tools 没装、没加入 `PATH`，或 `.env` 的 `ADB_PATH` 不对 | 按上文“电脑端安装 ADB”安装 Platform-Tools 并加入 `PATH`，或在 `.env` 把 `ADB_PATH` 设为 `adb.exe` / `adb` 的绝对路径 |
| 体检报 `.env` 缺失或配置错误 | 还没复制 `.env` 或键值写错/缺键 | `Copy-Item .env.example .env`（Linux 用 `cp`）后补齐需要的键，再重跑只读体检 |
| 体检报 `CONFIG_ERROR` / `ERROR` | 配置、ADB、设备、数据库或画像存在问题 | 按第 3 步的体检映射先修一项，再重跑 `python -m cli doctor check`，不要直接跑工作流 |

<details>
<summary>为什么用 `.venv`，以及默认配置是什么</summary>

- `.venv` 是项目专属的 Python 环境文件夹，和系统 Python 隔离；`requirements.txt` 固定了作者验证过的依赖版本。
- `.env.example` 中的常用默认值：`ADB_PATH=adb`、`ADB_KEYBOARD_PACKAGE=com.android.adbkeyboard`、`BATCH_SIZE=5`、`DAILY_JOB_LIMIT=10`、`JOB_COOLDOWN_MINUTES=30`、`MESSAGE_CLEANUP_DAYS=7`、`VISUAL_REVIEW_MODE=fallback`、`LLM_TIMEOUT_S=60`。
- 默认业务库是 `data/job_agent.sqlite3`，操作日志（trace）默认写入 `data/logs/`；两者都在被忽略的 `data/` 下。
- `requirements-dev.txt` 是开发期额外的检查工具（例如 Ruff）；只运行工具不需要装它。
- 配置对象不可变，未知键、非法值会报错；体检错误信息只显示键名和行号，不回显值或密钥。

</details>

## 2. 连接安卓手机

### 操作步骤

1. 在手机上打开“开发者选项”：常见入口是“设置 → 关于手机”，连续点击“版本号”约 7 次并按屏幕提示确认；不同品牌或系统版本的菜单名称和入口可能不同（例如可能在“系统”或“更多设置”里），以手机实际菜单为准。
2. 在“开发者选项”中打开“USB 调试”。
3. 用**支持数据传输**的 USB 线连接电脑，手机解锁并保持亮屏。
4. 手机弹出“允许 USB 调试吗？”时，由你本人在手机上点“允许 USB 调试”。
5. 在仓库根目录运行：

```powershell
adb devices -l
```

部分品牌在“开发者选项”里另有“USB 调试（安全设置）”或“输入模拟”类开关；如果点击/打字不生效，可按厂商官方说明检查。这里只作提示，本项目不要求也不指导你修改系统安全设置；解锁、登录、系统权限授权、安装应用等仍只能由你本人在手机上完成。

### 预期结果

输出中目标手机那一行应显示为 `device`，例如（序列号为虚构示例）：

```text
List of devices attached
R5CT30XXXXXX    device
```

第一列是这台手机的序列号，后面命令中统一用占位符 `SERIAL` 表示；第二列必须是 `device`。不要把示例里的虚构序列号当成真实设备，也不要编造序列号。

### `adb devices -l` 异常时怎么办

| 输出 | 含义 | 你在手机或线缆上做什么 | 处理后 |
|---|---|---|---|
| 无输出、只有表头，或设备未列出 | 电脑没认到手机 | 开启开发者选项（设置→关于手机→连续点击版本号约 7 次，不同品牌菜单可能不同）与 USB 调试；换能传数据的线和电脑 USB 口；保持解锁亮屏 | 重跑 `adb devices -l`，再 `python -m cli doctor check` |
| `unauthorized` | 手机还没允许这台电脑调试 | 在手机弹窗点“允许 USB 调试”（只能你本人点） | 重跑 `adb devices -l`，再 `python -m cli doctor check` |
| `offline` | 连接掉了或不稳定 | 拔线重连，必要时重新授权；换线/换口重试 | 重跑 `adb devices -l`，再 `python -m cli doctor check` |
| 多台都显示 `device` | 同时连了多台手机 | 按第一列序列号确认目标；不用的先断开，或在命令里显式带 `--serial SERIAL` | 重跑 `adb devices -l` 确认目标，再 `python -m cli doctor check` |

解锁、登录、系统权限授权、安装 BOSS 应用等只能在手机上由你完成，程序不能代做。

### 安装 ADBKeyBoard 输入法（发送消息必需）

程序发送消息时固定通过 ADBKeyBoard 输入法注入文本：键名 `ADB_KEYBOARD_PACKAGE` 来自 `.env`，默认 `com.android.adbkeyboard`。新职位固定招呼、未读回复、Inbox 人工回复等真实发送路径都使用它；ADBKeyBoard 不是可选或仅供测试的输入法。

1. 在手机上安装 ADBKeyBoard APK。它的公开仓库是 `https://github.com/senzhk/ADBKeyBoard`，按该仓库说明获取 APK 文件；在手机连好、`adb devices -l` 显示目标为 `device` 后，在仓库根目录运行（把占位符 `<apk 路径>` 换成你自己下载的 APK 文件路径）：
   ```powershell
   adb install <apk 路径>
   ```
   手机上出现安装确认或权限弹窗时由你本人操作；不要把 APK 路径、序列号或凭据写进仓库、文档或提交记录。
2. 安装后**不需要**把它设为默认输入法。程序发送消息前会读取当前默认输入法，用 `adb shell ime list -a -s` 检查配置包名下是否恰好注册一个组件，临时启用并选择它；发送结束后再恢复原默认输入法。你平时仍可照常使用自己原来的输入法。`doctor check` / `doctor fix` 本身不安装应用、也不切换输入法，临时切换只发生在真正发送消息的流程里。
3. 只读确认：运行 `adb shell ime list -a -s` 应能看到以 `com.android.adbkeyboard/` 开头的组件（包名按你的 `ADB_KEYBOARD_PACKAGE` 核对），或运行 `python -m cli doctor check` 看 `adb.ime` 项。`adb.ime` 要求该包名在手机上**恰好注册一个**输入法组件：恰好一个时 `PASS`；没有唯一就绪的 `device` 或 ADB 不可用时 `SKIP`（这只表示没查，要先连好唯一设备再复检）；该包未注册、注册了多个组件或查询失败时为 `ERROR`。
4. 如果 `adb.ime` 报该包未注册：确认 ADBKeyBoard 已安装、包名与 `ADB_KEYBOARD_PACKAGE` 一致；必要时重新安装同包名输入法。若报该包有多个组件：只保留/使用该包名下的一个组件，或把 `ADB_KEYBOARD_PACKAGE` 改为手机上唯一已注册组件、且支持程序使用的 ADB 广播输入协议的 ADBKeyBoard 输入法包名。修改 `.env` 后重跑只读 `python -m cli doctor check` 复检。

### 没有手机时也能做（不需要运行真实手机）

以下本地和离线检查不需要连接真实手机；本文的电脑端/手机端准备步骤本身也不构成真机验收（真机观察与确定性验收边界见 6.4 节和[测试验收体系说明](job-agent_测试验收体系_说明.md)）：

- 只读体检：`python -m cli doctor check`（设备相关项显示 `SKIP` 表示没查，不代表通过）
- 本地/离线自动测试：`python -m unittest discover -s tests -v`（使用合成夹具，不需要真实手机，也不能冒称为真机通过）
- 看待办摘要/详情：`python -m cli inbox list`、`python -m cli inbox show ITEM`（需已有同步数据）
- 初始化或维护画像：`python -m cli profile ...`
- 已有采集岗位样本、已确认画像和有效 LLM 配置时运行岗位市场分析：`python -m cli market analyze ...`

## 3. 只读体检

### 先运行

```powershell
python -m cli doctor check
python -m cli doctor check --json
```

`doctor check` 是只读检查：不创建文件、不启动 ADB server、不写手机、不发送消息。

- **默认输出多行文本**；加 `--json` 输出单行结构化 JSON（`--format json` 也可）。
- 退出码含义：

| 退出码 | 含义 |
|---|---|
| `0` | 没有 `CONFIG_ERROR` 或 `ERROR`（可以包含 `SKIP`） |
| `1` | 有 `ERROR`（运行环境或设备问题） |
| `2` | 有 `CONFIG_ERROR`（配置问题优先处理） |

- 状态含义：

| 状态 | 大白话 |
|---|---|
| `PASS` | 这一项已检查且就绪 |
| `SKIP` | 因前置条件没满足而没查（例如没有唯一设备时的设备项、普通检查未开启探针的探针项）；**不代表通过，也不代表已修好** |
| `CONFIG_ERROR` / `ERROR` | 这一项需要处理 |

### 体检结果到下一步

| 体检项 / 状态 | 白话解释 | 下一步 |
|---|---|---|
| `.env` 缺失或配置错误（`CONFIG_ERROR`） | 本机配置文件没建好或填得不对 | 从 `.env.example` 复制为 `.env` 并补齐键，重跑只读体检 |
| 数据库文件/目录/可写性（`ERROR` 或 `SKIP`） | 本地数据库或目录还没初始化，或权限不对 | 在你明确要求或排查后运行 `python -m cli doctor fix`，再重跑只读体检；已有文件不会被覆盖 |
| 找不到 ADB（`ERROR`） | 电脑上没找到手机调试工具 | 按第 1 步“电脑端安装 ADB”安装 Android SDK Platform-Tools 并加入 `PATH`，或在 `.env` 把 `ADB_PATH` 设为绝对路径，再重跑 |
| ADB server 未响应（`ERROR`） | ADB 后台服务没起来 | 用 `python -m cli doctor fix` 启动，再重跑 |
| 设备无输出、`unauthorized`、`offline`、多台设备（`ERROR`） | 手机没连好、没授权、掉线或多台同时连着 | 按第 2 步的分支表处理，再重跑 `adb devices -l` 和 `doctor check` |
| 输入法 `adb.ime` 报配置包未注册或注册了多个组件（`ERROR`） | 手机上没有检测到配置的 ADBKeyBoard 包名，或该包名下组件不唯一（查询失败时也会报 `ERROR`，先查 ADB 连接） | 按第 2 步“安装 ADBKeyBoard 输入法”用 `adb install <apk 路径>` 安装；核对 `ADB_KEYBOARD_PACKAGE`（默认 `com.android.adbkeyboard`）与手机一致，必要时改为手机上唯一已注册组件并支持该 ADB 广播输入协议的包名；再重跑只读体检 |
| 画像缺失（例如 `profile_missing`） | 还没有你确认过的本机资料库 | 先按[画像说明](job-agent_画像初始化与增量补充_设计说明.md)或 `resume-interview` skill 初始化并确认，再回来复检 |
| 探针 `SKIP` 或 LLM 配置缺失 | 普通体检默认不发探针；未读检查才默认发固定合成探针 | 普通体检的探针 `SKIP` 不是故障；检查模型连通性用 `python -m cli doctor check --workflow unread-messages`；配置缺失先补 `.env` |
| 应用 / 输入法检查 `SKIP` | 没有唯一可用设备，或 ADB 不可用，这一项先跳过 | 先把手机连成唯一 `device` 并确认 ADB 可用，再重跑；`SKIP` 不代表通过 |

任一非 `PASS` 时，先按上表修**一项**，重跑只读 `python -m cli doctor check`；修好之前不要直接跑工作流。

### 体检与 LLM 连通性探针

- 普通 `python -m cli doctor check` 默认**不发送**模型探针。
- `python -m cli doctor check --workflow unread-messages` 默认发送**一次固定合成连通性探针**，用来确认 `.env` 里的模型接口通不通。探针只发送预先写死的测试内容，不含业务消息、画像正文、联系人或凭据；超时取 `min(15 秒, LLM_TIMEOUT_S)`；不改设置、不重试、不使用备用模型。失败时只返回稳定错误码，例如 `llm_http_error`、`llm_timeout`、`llm_transport_error`、`llm_probe_invalid`。
- 用 `--no-probe-llm` 可关闭 doctor 的探针，只做本地配置/画像/提示词预检。未读工作流本身启动时仍会强制预检和探针。
- 未指定 workflow 的其他检查，只有显式 `--probe-llm` 才会发探针；`doctor fix` 不接受探针选项。

### `doctor fix` 做什么、不做什么

```powershell
python -m cli doctor fix
python -m cli doctor fix --workflow unread-messages
```

- 只在 CLI 已经能运行后使用；做受支持的本地安全修复（补齐缺失的数据库/目录、启动 ADB server 等）。
- 不安装 Python、不安装 ADB、不修改 `PATH`、不安装手机应用、不切换输入法、不覆盖已有配置或数据库（发送消息时临时启用/选择 ADBKeyBoard 并恢复原默认输入法由发送流程在运行期完成，不是 `doctor fix` 做的）。
- `--workflow unread-messages` 只创建缺失的模板/目录（如空事实画像、提示词/评估目录），保留已有文件。
- 修完后仍然重跑只读 `python -m cli doctor check` 复检。
- 体检通过只是本机环境就绪，**不是实机工作流验收**。

<details>
<summary>更多 doctor 子命令与退出码</summary>

`python -m cli doctor {status,adb,database,workflow,check,fix}` 都可用：

- `status`：汇总状态（默认子命令）。
- `adb`：只读诊断 ADB 二进制、server 和唯一设备；不启动 server，不回显序列号。
- `database`：只读核对数据库文件、七表和结构；不自动迁移或覆盖。
- `workflow`：工作流诊断占位报告；真实运行状态以业务表和运行记录为准。
- `check`：环境检查并附带未读共享预检；`--json` 受支持。
- `fix`：只做本地初始化和 ADB server 启动；每步幂等，不删除已生成文件，不停止已有 server。

`doctor check` 的错误只报告稳定信息，不回显 `.env` 值、序列号或凭据。

</details>

## 4. 运行第一条工作流

### 4.1 什么时候用哪个入口

下表列出主要入口，先看“前置”和“真实后果”再选择。详细参数展开见 4.3。

| 你想做什么 | 入口 | 前置 | 手机副作用 | 真实后果 |
|---|---|---|---|---|
| 看环境 / 设备 / 库状态 | `python -m cli doctor check` 及 `doctor status/adb/database/workflow` | 第 1 步；设备项需连手机 | 无 | 只读；不创建文件、不写手机 |
| 先看会清理哪些会话 | `python -m cli workflow cleanup --serial SERIAL --dry-run` | 连好手机 | 无（只读手机） | 只列出候选与统计，不删除、不写库 |
| 正式清理超期会话 | `python -m cli workflow cleanup --serial SERIAL --delete` | 连好手机 | **有** | 真实删除手机端超期 HR 会话，不可撤销；先审计后删除，遇到 `unknown` 停止；本地记录保留 |
| 投递新职位 | `python -m cli workflow new-jobs --serial SERIAL` | 连好手机；不要求 LLM | **有** | 真实打开职位、点沟通、发固定招呼；默认一轮 5 个、每日上限 10、冷却 30 分钟 |
| 处理未读 HR 消息 | `python -m cli workflow unread-messages --serial SERIAL` | 连好手机 + 已确认画像 + `.env` 有效 LLM 配置 | **有** | 打开未读会话（消耗手机端未读标记）并默认真实执行五类动作；unknown 不重放 |
| 处理单个已保存会话 | `python -m cli workflow unread-reply --serial SERIAL --conversation KEY_OR_ITEM` | 连好手机 + 该会话已在业务库 + 画像 + LLM 配置 | **有** | 只定位该会话，不扫列表、不补读完整历史；可能发送回复或顶部动作；unknown 不重放 |
| 看/处理本地待办 | `python -m cli inbox ...` | 本地已有业务数据；`verify/reply/reconcile` 需连手机 | 视子命令 | `list/show/dismiss/supplement` 是本地命令；`verify/reconcile` 只读设备；`reply` 有发送副作用 |
| 维护本机画像与简历 | `python -m cli profile ...` | 本地运行（`extract` 调用受限 LLM） | 无 | 本地读写；只有显式确认的 `answerable` 事实会用于回复 |
| 看自动调度建议 / 自动串行执行 | `python -m cli auto plan` / `python -m cli auto run --serial SERIAL` | plan 可选查设备；run 需连好手机 | plan 无；run **有** | run 按未读 → 新职位 → 清理串行真实执行；unknown 隔离并切只读；可能 halted/review_required |
| 分析岗位样本池 | `python -m cli market analyze ...` | 已采集岗位样本 + 已确认画像 + 有效 LLM 配置 | 无 | 只读业务库，报告与缓存写入忽略目录；0 或 2–19 条样本返回 `insufficient_sample`，1 条生成单职位报告，20 条及以上生成市场报告 |
| 查已采集职位 | `python -m cli query jobs` | 本地业务库 | 无 | 只读查询 |
| 操作当前聊天顶部动作 | `python -m cli workflow chat-shortcut --serial SERIAL --action ...` | 连好手机，当前在目标聊天 | **有** | 单次点击/确认/取消；不读业务库、不调用模型；unknown 不重放 |
| 修复本地初始化问题 | `python -m cli doctor fix` | CLI 能运行 | 无（可能启动 ADB server） | 本地安全修复；不安装环境、不覆盖已有文件、不接受探针 |

**推荐的第一条命令**：

- 连好手机、想零风险观察：先跑 `python -m cli workflow cleanup --serial SERIAL --dry-run`。
- 还没连手机：先跑 `python -m cli doctor check`；本地待办用 `inbox list`；画像用 `profile`。
- 想跑未读 HR：先跑 `python -m cli doctor check --workflow unread-messages`，确认预检与探针通过。
- 想跑新职位：先确认 `.env` 中批次与冷却配置，再运行 `new-jobs`；命令会真的发送固定招呼，默认受批次大小、每日上限和冷却约束。

### 4.2 只读与副作用速查

| 类别 | 命令 |
|---|---|
| 只读，不改手机状态，也不改业务数据 | `doctor check/status/adb/database/workflow`（部分只读查询 ADB/设备）、`query jobs`、`auto plan`（不带 `--device-available auto` 时不查设备；带时只读查询 adb）、`inbox list`、`inbox show`、`market html-verify`、`cleanup --dry-run`（只读扫描设备与计数，不删除、不写库） |
| 只改本机文件/本地记录，不操作手机 | `doctor fix`（本地初始化，可能启动 ADB server）、`profile init/import/apply/render/pending/extract`、`inbox dismiss`、`inbox supplement`、`market analyze`（读业务库、调用 LLM、写忽略目录；不写业务库） |
| 读手机但只读，会写本机核对/审计记录 | `inbox verify`、`inbox reconcile`、`inbox reconcile-reply` |
| 有真实手机副作用 | `workflow new-jobs`、`workflow unread-messages`、`workflow unread-reply`、`workflow chat-shortcut`、`cleanup --delete`、`inbox reply`、`auto run` |

打开未读会话（`unread-messages` 或 `unread-reply`）本身会消耗手机端未读标记；即使关闭发送类动作，这一点仍然发生。`auto run` 会按优先级串行调用有副作用的工作流；`inbox reply` 和 `cleanup --delete` 都不可由程序撤回。

### 4.3 各入口详细说明

<details>
<summary>new-jobs：投递新职位</summary>

```powershell
python -m cli workflow new-jobs --serial SERIAL
python -m cli workflow new-jobs --serial SERIAL --manual
python -m cli workflow new-jobs --serial SERIAL --profile llm/profile/profile.local.json --evidence-dir data/acceptance
```

- **什么时候用**：想在 BOSS 职位列表中挑新职位、点沟通并发送固定招呼时。
- **前置**：连好手机；不需要 LLM 配置。
- **默认与参数**：
  - 一轮最多处理 `BATCH_SIZE=5` 个职位、自然日最多完成 `DAILY_JOB_LIMIT=10` 个、职位间冷却 `JOB_COOLDOWN_MINUTES=30` 分钟（来自 `.env`）。
  - 固定招呼不调用 LLM；默认句为“您好，我是求职者本人独立开发的求职智能体（非 BOSS 直聘官方功能），代为与您沟通，更多信息见 www.miidea.top”，明确不是 BOSS 直聘官方或内置功能并附个人主页，不含 GitHub 项目链接；可用本机画像的 `new_job_greeting` 覆盖。`--profile` 指定画像路径（默认 `llm/profile/profile.local.json`）。
  - `--manual` 只跳过冷却，自然日日限仍生效。
  - `--evidence-dir DIR` 可选：把打开职位的点击前后证据写入该目录，建议放在忽略的 `data/acceptance` 下；默认不启用。
  - `--max-seconds` 为正整数，默认 600，是本轮总时间预算；剩余时间不足时会提前停手，不打开职位、不沟通、不发送。
  - 不支持 `--db`，传入会被明确拒绝。
  - 已完成的职位和待核对（`needs_reconciliation`）职位会跳过，并继续处理后续未联系职位；不会对被跳过的职位执行打开、沟通或发送。
- **真实后果**：真实操作手机上的 BOSS 应用并可能发送固定招呼；结果 `unknown` 保留审计、不重放。
- **验收边界**：核心流程已有真机现场运行记录并发送固定招呼；去重跳过、预算停手、遗留草稿替换等由合成合同测试覆盖；真实职位状态只作现场观察，不作为验收通过前置条件。当前剩余测试体系问题见[测试验收体系说明](job-agent_测试验收体系_说明.md)。

</details>

<details>
<summary>unread-messages：处理未读 HR 消息</summary>

```powershell
python -m cli workflow unread-messages --serial SERIAL
python -m cli workflow unread-messages --serial SERIAL --max-conversations 2
python -m cli workflow unread-messages --serial SERIAL --no-authorize-replies --no-authorize-resume --no-authorize-wechat --no-authorize-phone --no-authorize-delete-rejected
```

- **什么时候用**：想采集并处理手机上的未读 HR 会话时。
- **前置**：连好手机 + 已确认画像 + `.env` 中有效的 `LLM_BASE_URL`、`LLM_MODEL`、`LLM_API_KEY`。开工前会做共享配置/画像/提示词/隐私预检与固定合成探针；失败返回 `preflight_failed` 和稳定原因码，不打开数据库、不创建设备、不消耗未读。
- **默认与参数**：
  - 打开未读会话会消耗手机端未读标记。
  - 五类动作**默认全部开启并真实执行**：文字回复、发简历、换微信、换电话、删除被明确拒绝的会话（只删手机端，本地记录保留）。对应的 `--no-authorize-replies`、`--no-authorize-resume`、`--no-authorize-wechat`、`--no-authorize-phone`、`--no-authorize-delete-rejected` 可逐项关闭；关闭后该动作只做判断和记账，不产生设备副作用。也可显式用 `--authorize-*` 开启。
  - `--max-conversations N`：正整数，限制本次最多实际打开/采集的会话数；达到上限后停止扫描并恢复筛选。
  - `--max-seconds`：默认 600；传 `0` 表示本次不设整批总时限，负数非法；有限正整数保留预算语义。
  - `--db PATH`：仅本次覆盖业务库路径，必须已存在、通过 `quick_check` 且包含完整七表；不读取额外配置文件。`--profile PATH` 指定画像。
  - `--dry-run`/`--delete` 在工作流子命令中只属于 `cleanup`（`auto run --dry-run` 的语义见 auto 一节）；传给未读工作流会返回 `dry_run_unsupported`/`delete_unsupported`。
- **真实后果**：可能真实发送消息、发简历、交换联系方式或删除会话；`unknown` 会写入待办（`unknown_send`、`unknown_action`、`unknown_delete`）并要求只读核对，不重放。
- **验收边界**：五类授权开关、语义分支、审核 hold、needs_review、unknown 不重放与恢复/调度由合成合同测试和回放场景覆盖；已有真机现场运行记录（含真实发送回复）。依赖真实 HR 回复内容的分支不作可排期必达的验收场景，真实手机运行只作现场观察。测试体系与当前遗漏见[测试验收体系说明](job-agent_测试验收体系_说明.md)。

</details>

<details>
<summary>unread-reply：处理单个已保存会话</summary>

```powershell
python -m cli workflow unread-reply --serial SERIAL --conversation CONVERSATION_OR_ITEM
```

- **什么时候用**：已经有一个保存在业务库里的会话目标（精确 `conversation_key` 或 Inbox `item_id`），只想处理这一个会话时。
- **前置**：连好手机 + 目标会话已在业务库 + 已确认画像 + 有效 LLM 配置；共享预检与探针同样会先执行。
- **行为与参数**：
  - `--conversation` 必填；目标会话必须已保存，允许会话已是已读状态。
  - 不应用未读筛选、不扫描列表、不补读完整历史；只按已保存引用打开目标。
  - 当前视口里没有 HR 文本入站时，会有界向上滚动到最近入站视口，并以重算后的键为目标；仍找不到或到达顶部仍无入站则暂停（例如 `latest_inbound_unavailable`），不补读完整历史。
  - 五类动作默认开启，可用对应的 `--no-authorize-*` 关闭（与 `unread-messages` 相同）；`--max-seconds` 为正整数（默认 600，`0` 非法）；`--db`、`--profile` 可选。
- **真实后果**：可能真实发送回复或执行顶部动作；`unknown` 保留现场与审计，不重放。
- **结果码**：`sent` 已发送、`no_reply` 按判断决定不发送回复（不是发送失败）、`not_found` 没找到该会话、`blocked` 被拦下（例如已有未决记录）、`unknown` 结果不明。`actions` 中 `performed` 已执行、`not_performed` 未执行、`unknown` 不明、`skipped` 跳过。
- **验收边界**：已有部分真机运行/观察记录；关闭开关模式已有一次真机运行（只判断、未发送，返回 `no_reply` 表示没有可发内容）；默认授权下的发送路径与完整异常情形仍待验收。

</details>

<details>
<summary>inbox：本地待办箱</summary>

```powershell
python -m cli inbox list
python -m cli inbox list --needs-review --format json
python -m cli inbox show ITEM
python -m cli inbox show ITEM --format json
python -m cli inbox dismiss ITEM --reason "已确认处理"
python -m cli inbox supplement --item ITEM --format json
python -m cli inbox verify ITEM --serial SERIAL
python -m cli inbox reply ITEM --text-file data/inbox/reply.txt --serial SERIAL
python -m cli inbox reply ITEM --text-file data/inbox/reply.txt --serial SERIAL --confirmed-replace-draft
python -m cli inbox reconcile --all --serial SERIAL
python -m cli inbox reconcile-reply ITEM --decision-id N --serial SERIAL --confirmed-not-sent
python -m cli inbox reconcile-reply ITEM --decision-id N --serial SERIAL --confirmed-sent
python -m cli inbox reconcile-reply ITEM --decision-id N --serial SERIAL --auto-verify-sent
python -m cli inbox reconcile-reply --all --serial SERIAL --auto-verify-sent
```

- **什么时候用**：未读工作流等流程把拿不准的事记成待办后，用来查看、核对、补充资料、人工回复或关闭。
- **本地命令（不碰手机、不调用模型）**：
  - `list`：查看上次同步结果。会显示 `data_asof`，提醒你这不是手机实时未读；只含身份、时间、状态、原因码等摘要，**不含聊天正文**。`--status` 按展示状态过滤，`--needs-review` 只看待人工处理项，`--since`、`--limit`、`--run` 过滤，`--format text|json` 选输出格式。
  - `show ITEM`：查看指定待办的正文、上下文、原因、草稿和当前披露配置。**这是唯一会向屏幕打印聊天正文的命令**；`review:<id>` 审核项返回 `contains_chat_body=false`、不含正文。汇报时不要把正文贴到对话、日志或报告里。
  - `dismiss ITEM --reason "..."`（或 `--note`）：只关闭指定的那一条本地待办并保留审计，不批量、不跨会话，也不撤回手机上已经发生的动作；可用 `--followup-id N` 精确指定待办主键（与 `item` 二选一）。
  - `supplement`：先导出待补充问题，再由你填写确认后的答案文件回写画像：`--answers-file data/inbox/answers.json`，格式示例 `{"answers":[{"fact_id":"years_experience","text":"3 年后端经验","confirmed":true}]}`。只接受本次导出过的问题键；`confirmed=false` 保持待人工；只改本机资料，不发送消息、不自动关闭待办。
- **设备命令**：
  - `verify ITEM|--all --serial SERIAL`：只读核对设备上的待办；`--max-seconds` 默认 90；证据不足保持 pending。
  - `reply ITEM --text-file PATH --serial SERIAL`：文件原文及换行原样发送，是会话级授权；发送前重新核对会话身份与最新尾部，只发送一次；`unknown` 不重放，保留待办。输入框已有未知非空草稿时默认 `draft_present` 拒绝且不触碰输入框；只有你明确确认“该草稿不是本人留下、同意清空后重发”时才额外加 `--confirmed-replace-draft`（默认关闭）：程序仅在 verify 已观察到草稿哈希、发送前草稿仍精确一致时清空重输并发送，期间草稿改变/消失/变成其它草稿会拒绝，审计只记录哈希不记录正文。`--max-seconds` 默认 90。
  - `reconcile ITEM|--all --serial SERIAL`：只读核对顶部入口相关的 unknown 并原子收敛本地记录，不发送、不删除；`--max-seconds` 默认 90，`0` 表示整批不设总时效（单目标取证仍 90 秒上限）。
  - `reconcile-reply ITEM --decision-id N --serial SERIAL --confirmed-not-sent`：仅在你明确确认某次回复**未发出**、且只读核对确认无未记录出站后，把对应的 unknown 人工回复预占收敛为 `not_performed` / `confirmed_not_sent`，保留历史与证据；收敛后可再用同一会话 `inbox reply` 重试。
  - `reconcile-reply ITEM --decision-id N --serial SERIAL --confirmed-sent`：仅在你明确确认某次回复**已送达**、且程序从聊天底部向上逐条比对本地已保存历史（命中第一条本地已有锚点即停，仅核对锚点之后到最底部的新增后缀；卡片/日期/送达等非消息上下文不参与拼接，滚动仅用于移动视口）确认新增后缀中恰好一条未记录文本出站原文哈希与预留记录精确一致且顺序位于目标入站之后时，收敛为 `performed` / `sent` 并保存唯一出站、结清待办；无本地锚点/锚点冲突、目标缺失/不符/重复/身份歧义、顺序不清、预算耗尽、零匹配/多匹配/哈希不符/额外未记录出站/身份异常或状态不符都会保持 unknown 且不写库，不发送不重放；重复执行已收敛项返回 `already_closed`。
  - `reconcile-reply ... --auto-verify-sent`：无需你再次确认，程序自己只读核对；只有同时满足会话身份匹配、本地历史锚点/顺序通过、新增后缀恰好一条未记录出站且原文哈希与预留记录完全一致、页面明确显示 `送达`/`已读` 等送达状态且没有其它未记录出站或矛盾时才自动收敛为 `performed`/`sent`（记 `resolution=auto_verified_sent` 自动来源审计）；发送中、发送失败、未读、无送达状态、仅有输入框草稿、零匹配、多匹配、哈希不符、身份/锚点/顺序冲突或预算耗尽都保持 `unknown` 零写库并返回稳定原因；不发送、不点击、不重放，也绝不自动 `confirmed_not_sent`。与 `--confirmed-not-sent`/`--confirmed-sent` 三选一，缺省或同给多模式返回参数错误（退出码 2）；加 `--all` 时批量扫描全部 unknown 人工回复，逐项只读收敛、失败保持 unknown 并继续其它项（自动单条/批量 `--max-seconds 0` 表示整批无总时效但每个设备动作仍使用有限超时，显式确认模式不接受 `--all`）。
  - `reconcile-reply` 三种模式必须显式三选一：缺省会返回 `inbox_reconcile_reply_confirmation_required`、同时给出会返回 `inbox_reconcile_reply_confirmation_conflict`（均退出码 2），不能自动推断；发现未记录出站时未发出模式仍拒绝，不会误走已发送分支。
- **设备互斥**：所有 CLI 设备工作流按 `--serial` 共用同机 OS 文件锁；锁被占用时立即返回 `device_busy`（退出码 1），不等待、不抢占；进程退出自动释放；不保证跨主机排他。
- **验收边界**：`inbox reply` 人工回复已有真机现场发送成功并核验为新增出站、归档 completed 记录；`inbox reply --confirmed-replace-draft` 显式确认清空现有草稿入口有合成合同测试覆盖；`inbox reconcile-reply --confirmed-not-sent` 已有真机现场验证收敛后同会话重试发送成功记录；`inbox reconcile-reply --confirmed-sent` 与 `--auto-verify-sent`（含批量）为离线合成实现与合同测试覆盖、尚未实机（从聊天底部向上比对本地已保存历史，命中首个本地锚点即停并仅核对新增后缀；含大卡片/变长消息、无锚点/目标缺失或冲突/多候选/哈希不符/顺序不清/预算耗尽、送达状态门槛与幂等回归）；`inbox reconcile --all` 已有真机现场成功收敛旧 `unknown_action` 记录；其余边界由合成合同测试覆盖，真实发送/删除只作现场观察。`supplement` 的本地问题导出与已确认答案回写属于纯本地/离线能力，由本地测试覆盖。

</details>

<details>
<summary>cleanup：消息清理</summary>

```powershell
python -m cli workflow cleanup --serial SERIAL --dry-run
python -m cli workflow cleanup --serial SERIAL --delete
```

- **什么时候用**：想先查看、或正式删除手机端早于保留期的 HR 会话时。
- **前置**：连好手机。必须显式二选一：`--dry-run` 或 `--delete`，互斥；两者都不给返回 `mode_required`（这是提示你二选一，不是清理失败），同时都给返回冲突提示（`dry_run_delete_conflict`）。
- **`--dry-run`（只读）**：按 `MESSAGE_CLEANUP_DAYS`（默认 7，正整数天，严格按 N 个 24 小时计算截止时间）扫描并分类，输出脱敏汇总；不删除、不写业务库、不保存证据、不切换筛选。
- **`--delete`（真实副作用，不可撤销）**：按当前实现依次执行：
  1. 打开并校验既有业务库（缺失/结构不符返回 `database_unavailable`），登记运行；
  2. 清除运行前列表已有的筛选并核验“未筛选”；筛选状态未知或取消失败时**零删除**停止；
  3. 从可确认的最旧端出发，以小步滚动保证相邻视口重叠，向较新方向扫描；
  4. 只删除时间严格早于截止时间、身份完整唯一且没有 pending Inbox 待办的 HR 会话；**未读状态不豁免**；时间、身份或分类不确定的候选跳过；
  5. 每条删除先写本地审计，再执行一次手机端删除；审计失败不删除；
  6. 结果为 `unknown` 或明确未删除时立即停止整批，不重试、不二次删除；
  7. 不应用任何“已读/未读”筛选，也不恢复运行前的筛选；手机端会话删除后，本地消息与会话记录保留；
  8. 只有明确确认列表顶部和底部才视为完整；到达约 30 天的可见底部不证明更早历史已经覆盖。
- **参数**：`--max-seconds` 为正整数（默认 600）；`--db`、`--manual`、`--action`、其他工作流授权参数和 `--evidence-dir` 不受支持。
- **验收边界**：`cleanup --delete` 已真机实际执行并成功删除超期会话（本机数据库记录保留）；但整批仍可能返回 `partial / top_not_verified`（列表顶部覆盖未证明），列表底部约 30 天边界未证明，完整扫描覆盖尚未全量验收；小步滚动保留重叠视口是离线候选做法，真实滚动速度未在真机校准。

</details>

<details>
<summary>profile：画像初始化、导入与简历</summary>

```powershell
python -m cli profile init --profile llm/profile/profile.local.json --disclosure "我是求职者本人独立开发的求职智能体（非 BOSS 直聘官方功能），代为与您沟通。项目实现：https://github.com/bin448482/job-agent" --salary-floor-k 20
python -m cli profile import --from data/resume-input.md --profile llm/profile/profile.local.json --out data/profile/candidates.json
python -m cli profile apply --candidates data/profile/candidates.json --confirm-ids <已核实候选ID> --profile llm/profile/profile.local.json
python -m cli profile render --profile llm/profile/profile.local.json --template default
python -m cli profile pending --db data/job_agent.sqlite3 --profile llm/profile/profile.local.json
python -m cli profile extract --db data/job_agent.sqlite3 --profile llm/profile/profile.local.json
```

- **什么时候用**：建立/补充本机画像与简历，或从待办问题整理回答时。
- **纯本地（`extract` 除外）**：除 `extract` 会调用受限 LLM 外，这些命令不依赖模型；它们都不操作手机、不发送消息。`init` 从虚构模板创建空事实画像（不覆盖已有文件）；`import` 对 Markdown/文本或 ResumeData JSON 做确定性解析，输出**待确认候选**（不调用模型）；`apply` 必须用 `--confirm-ids` 或 `--confirm-all` 显式确认后才写入画像；`render` 生成派生 HTML 与 canonical JSON（模板 `default` / `timeline` / `modern`，输出默认 `data/resume`）；`pending` 汇总待补事实并写出答案模板；`extract` 从人工已核验答复中调用受限 LLM 抽取待确认候选，仍须经 `apply` 确认。
- **默认路径**：`--profile` 默认 `llm/profile/profile.local.json`；真实画像必须放在被忽略的本机路径，不能提交。
- **事实规则**：只有用户确认且 `handling="answerable"` 的事实会进入模型投影并用于生成个人事实回复；`needs_human`、`internal_only` 等未确认/内部事实不会用于回复。`salary_floor_k` 只供程序做薪资底线判断，不投影给模型。`identity.disclosure` 是必填身份披露文本，最多 100 字符，拒绝电话、邮箱等联系方式；默认模板为“我是求职者本人独立开发的求职智能体（非 BOSS 直聘官方功能），代为与您沟通。项目实现：https://github.com/bin448482/job-agent”，明确不是 BOSS 直聘官方或内置功能并附项目实现链接，用户通过 `--disclosure` 提供的自定义句仍按原样使用；程序按同会话历史出站只在尚未披露时追加一次，历史已有完整披露句/项目链接时不重复。
- **相关入口**：复杂访谈或资料整理可用 [`resume-interview` skill](../skills/resume-interview/SKILL.md)；完整合同见[画像初始化与增量补充设计说明](job-agent_画像初始化与增量补充_设计说明.md)。
- **验收边界**：属于纯本地/离线能力（不操作手机），已在本地和假数据上验证；不能用真机工作流验收替代；公开示例不使用真实画像。

</details>

<details>
<summary>auto：只读调度建议与自动串行执行</summary>

```powershell
python -m cli auto plan --serial SERIAL
python -m cli auto run --serial SERIAL
python -m cli auto run --serial SERIAL --dry-run
```

- **`auto plan`（只读）**：只计算下一步建议，不执行任何任务。优先级为未读 > 新职位 > 清理 > 空闲；`--format` 默认 `json`。`--device-available auto` 只读查询 adb 且需要 `--serial`；`--unread-pending` 由调用方提供（默认 0）；`--cleanup-due auto|yes|no` 控制清理是否到期判断。存在 pending 的 `unread_review` 审核项时建议为 `idle/review_pending`。不登记运行、不取设备锁、不写业务库。
- **`auto run`（真实副作用）**：手动启动一次 supervisor，按优先级串行调用现有工作流：
  - 先只读核对以前顶部入口的 unknown（需要时调用只读 reconcile）；若还存在 unknown 人工回复预占，再只读调用 `inbox reconcile-reply --all --auto-verify-sent` 尝试自动收敛已明确送达的唯一哈希匹配回复（摘要记在 `reply_unknown_preflight`，失败或仍未收敛只报告、不阻塞后续流程，不发送消息）；
  - 未读最高优先级，调用时内部使用 `--max-seconds 0` 且不设子进程硬超时；只有未读 `completed` 才释放未读优先级；
  - 未读非完成结果分三类：A（系统/执行问题）同一轮有界重试，耗尽后以 `needs_user`（`category=A`、`kind=retry_exhausted`、`stopped_reason=unread_incomplete`）非静默停机；B（意图/人工判断）与 C（需用户确认）不重试，写入持久 `unread_review` 待审核项并以 `stopped_reason=review_required` 非静默停机；`unknown` 隔离并切只读（后续只允许 `cleanup --dry-run`，`needs_user.kind=unknown_quarantine`）；设备断开以 `needs_user.kind=device_disconnected` 非静默停机；
  - 发生需要用户处理的停机时，不执行 `cleanup --delete` 或 `new_jobs`；`status=halted` 时退出码 1；
  - 夜间时段（默认 22:00–08:00）只暂停新职位，未读与清理保持可用；新职位与清理仍受 `workflow_timeout_s`（默认 600）约束；
  - `--max-actions` 默认 20、`--max-idle-waits` 默认 4、`--unread-refresh-s` 默认 900；
  - `--dry-run` 强制只读：只执行 `cleanup --dry-run`，不处理未读/新职位。
- **`halted` 之后怎么做**：`auto run` 的 stdout 是单行 JSON，不会停下来等你在终端输入。需要处理时，读 `needs_user` / `pending_reviews`，用白话向用户说明停在哪一类（A/B/C/unknown/device）；不要替用户自动批准或改写为 `completed`；用户明确决定后，可用 `inbox list --needs-review`、`inbox show review:<id>`、`inbox dismiss review:<id> --note "用户确认的处理说明"` 或建议的只读核对入口处理，再重跑 `auto run` 续跑。存在 pending `unread_review` 时，重跑会再次以 `review_required` 停机。
- **验收边界**：调度、未读 A/B/C/unknown/device 分类、重试耗尽停机与只读 reconcile 等由合成合同测试覆盖；已有真机现场运行记录，真实未读结果与页面状态只作现场观察，不作为验收通过必要条件。

</details>

<details>
<summary>market：岗位市场分析</summary>

```powershell
python -m cli market analyze --title-contains 后端 --since 2026-09-01 --profile llm/profile/profile.local.json
python -m cli market html-verify --brief PATH --html PATH
```

- **什么时候用**：已有已采集的岗位样本池、已确认画像和有效 LLM 配置，想分析“市场要什么技能、我已能证明什么、还缺什么”时。
- **行为**：
  - 只读既有岗位库（缺库不创建），不操作设备、不写业务库、不改画像、不登记运行。
  - 需要有效 LLM 配置；模型负责给岗位描述打标签、把画像事实映射到标签；程序负责聚合与确定性渲染。
  - 样本数量：0 条或 2–19 条返回 `insufficient_sample`；1 条生成单 JD 报告（仅 Markdown）；20 条及以上生成市场报告。
  - 市场报告固定同时输出 Markdown 与同名单文件 HTML；HTML 默认由程序模板确定性生成（`--html-style default`）。显式 `--html-style agent` 时 CLI 只写 Markdown、统计摘要和 HTML 目标路径，由外部 agent 写页面后再用 `python -m cli market html-verify --brief PATH --html PATH` 校验；`--html-style model` 由 CLI 流式调用模型，失败或校验不过会回退程序模板并在结果中标明。
  - 常用参数：`--db PATH`、`--platform boss|liepin`、`--title-contains TEXT`（可重复）、`--since`、`--until`、`--location-contains`、`--max-jobs N`、`--out DIR`（默认 `data/reports`）、`--refresh-extractions`、`--refresh-profile-map`、`--probe-llm`。
  - 报告与缓存写入忽略目录（`data/reports/`、`data/market/cache/`）；退出码 0 成功、2 参数/配置错误、1 语料/模型/写入失败。
- **边界**：报告只代表你采集到的这批样本，不代表整个市场；属于纯本地/离线能力（不操作手机），离线可用，不是真机工作流，也不能用真机工作流验收替代。

</details>

<details>
<summary>chat-shortcut 与 query jobs</summary>

- **chat-shortcut**：当前聊天顶部入口的单次操作，不读业务库、不调用 LLM。

  ```powershell
  python -m cli workflow chat-shortcut --serial SERIAL --action resume
  python -m cli workflow chat-shortcut --serial SERIAL --action confirm-resume
  python -m cli workflow chat-shortcut --serial SERIAL --action cancel --expect-conversation CONVERSATION_KEY
  ```

  `--action` 取 `resume`、`confirm-resume`、`wechat`、`confirm-wechat`、`phone`、`confirm-phone` 或 `cancel`。入口/确认/取消按当前页面精确标签单次点击；看到确认弹窗或点击确认**不**代表对方已接受或已经交换成功；结果不明时保留点击事实，不自动重放。`--expect-conversation KEY` 用于取消后核对原会话；`--max-seconds` 为正整数。已有部分真机观察/运行记录，不等同端到端通过；正式 CLI 发送路径与完整异常情形尚未全部验收。

- **query jobs**：只读查询已采集职位。

  ```powershell
  python -m cli query jobs --pending --limit 10 --format json
  ```

  支持 `--pending`、`--limit N`（默认 10）、`--platform PLATFORM`、`--db PATH`、`--format text|json`。

</details>

### 4.4 如何停止

- 随时可以在终端按 `Ctrl+C`，或直接拔掉数据线 / 在手机上关闭 USB 调试。不需要先征得程序同意。
- 已经发出的动作可能已经生效；停下后程序不会自动重放，也不会自动重连或自动续跑。
- 运行中断开连接会停止当前步骤，或留下 `unknown` / 未核实状态；此时保留现场，不要重复点击或重复命令。
- 重新连接后先运行只读 `python -m cli doctor check`，确认设备与配置就绪，再由你决定是否重新触发命令。

## 5. 看懂输出、待办与异常

### 5.1 输出与退出码

工作流命令在 stdout 输出**单行 JSON**（已脱敏，通常不含聊天正文、控件标签、证据绝对路径）。初学者先看 `status` 与 `reason`，再看 `actions` / `counts` 等计数。

- 单会话回复的结果码：`sent` 已发送、`no_reply` 按判断决定不发送回复（不是发送失败）、`not_found` 没找到会话、`blocked` 被拦下（例如已有未决记录，先只读核对）、`unknown` 结果不明（保留现场与审计、只读核对、不重放）。
- 顶部动作结果：`performed` 已执行、`not_performed` 未执行（先看审计原因，删除类 `not_performed` 与 `unknown` 都不重试）、`unknown` 不明、`skipped` 跳过（按跳过原因处理后只读复检）。
- 一般退出码：`0` 完成、`2` 参数/配置错误、`1` 失败、被拦下或结果不明。个别命令有细化：

| 命令 | 退出码补充 |
|---|---|
| `doctor check` | 2 优先于 1：有 `CONFIG_ERROR` 返回 2；否则有 `ERROR` 返回 1；否则 0 |
| `workflow unread-messages` | `status` 为 `completed` 或 `partial` 返回 0，其他返回 1 |
| `workflow unread-reply` | `sent` / `no_reply` 返回 0，其余返回 1；参数错误 2 |
| `workflow cleanup` | 按合同完成返回 0，失败/未完成返回 1；参数错误 2 |
| `workflow new-jobs` | `completed` / `skipped` 返回 0，其余返回 1；参数错误 2 |
| `inbox verify` | `verified`/`missing`/`ambiguous`/`superseded` 返回 0；`unverified`/`blocked`/`unknown` 返回 1 |
| `inbox reconcile` | `reconciled_performed`/`reconciled_not_performed`/`reconciled_superseded` 返回 0；`blocked`/`unknown` 返回 1 |
| `inbox reconcile-reply` | `confirmed_not_sent`/`confirmed_sent`/`auto_verified_sent` 返回 0；`blocked`/`not_performed`/`unknown` 返回 1；缺任一模式、多种模式同给或参数错误返回 2 |
| `inbox` 本地命令（list/show/dismiss/supplement） | 0 完成；2 参数/配置错误；1 查无目标、库/审计或状态错误 |
| `market analyze` | 0 成功；2 参数或配置错误；1 语料、模型或写入失败 |
| `auto run` | `status=halted` 时退出码 1，正常结束 0，参数/配置/库错误 2 |

### 5.2 `unknown` 是什么，为什么不能重试

`unknown` 表示动作可能已经发生，但程序无法确认结果（例如点了发送却看不到回显，或点了删除却无法确认是否成功）。**不要重发、不要自己再点一次确认**：第一次可能已经成功，重发会重复打扰 HR 或重复删除。程序的合同是保留现场、记录审计、只读核对。

`unknown` 后按顺序做：

1. **停止点击、不重放**：不要自动重试，也不要再次执行原命令。
2. 运行 `python -m cli inbox list` 或 `python -m cli inbox list --needs-review --format json`，先确认对应哪条待办、原因码是什么（一般 `unknown_send`、`unknown_action`、`unknown_delete`）。
3. 用 `python -m cli inbox show ITEM` 看该待办详情。**汇报时不要粘贴正文**，只给概括和本机位置。
4. 按待办类型只读核对：
   - 一般待办：`python -m cli inbox verify ITEM --serial SERIAL`；
   - 顶部入口（如 `unread_resume`）相关的 unknown：`python -m cli inbox reconcile --all --serial SERIAL`（只读取证、原子收敛本地记录，设备侧不重放）；
   - 拒绝删除的 `unknown_delete`：绝不二次删除，只按要求只读返回消息列表，等核对；
   - 人工回复的 unknown（`hr_followup_reply`）：可按下面方式显式确认，或在页面明确送达/已读时让程序自动只读收敛：确认“未发出”且只读核对无未记录出站时，`python -m cli inbox reconcile-reply ITEM --decision-id N --serial SERIAL --confirmed-not-sent` 收敛为 `not_performed` / `confirmed_not_sent`，之后可再用同一会话 `inbox reply` 重试；确认“已送达”且程序从聊天底部向上逐条比对本地已保存历史（命中第一条本地已有锚点即停，仅核对锚点之后到最底部的新增后缀；卡片/日期/送达等非消息上下文不参与拼接，滚动仅用于移动视口）确认新增后缀中恰好一条未记录文本出站且原文哈希与预留记录精确一致且顺序位于目标入站之后时，`python -m cli inbox reconcile-reply ITEM --decision-id N --serial SERIAL --confirmed-sent` 收敛为 `performed` / `sent` 并保存唯一出站、结清待办，不重发；若页面还明确显示该出站已 `送达`/`已读`（且新增后缀没有其它未记录出站或矛盾），也可以运行 `--auto-verify-sent` 或批量 `--all --auto-verify-sent` 自动只读收敛（`auto run` 预检也会尝试，失败不阻塞普通流程），无需人工确认；发送中/失败/未读/无状态/草稿/多匹配/哈希不符/身份或锚点冲突仍保持 `unknown` 零写库。无本地锚点/锚点冲突、目标缺失/不符/重复/身份歧义、顺序不清、预算耗尽、证据不足、哈希不符、发现歧义出站或状态不符都会拒绝且不写库，不会自动降级或误切模式。
5. 证据不足时保持待办 `pending`，不要靠猜测关掉；保留现场，等人工打开手机核对或由你决定，程序不会自动恢复或重放。
6. `python -m cli inbox dismiss ITEM --reason "..."` 只关闭指定的那一条本地待办并保留审计；它不撤回已经发生的手机动作，也不批量关闭。

如果你只是中途想停：随时 `Ctrl+C` 或拔线；停下后不重放；重连先跑只读 `doctor check`。

### 5.3 `auto run` 停机与 `unread_review`

`auto run` 遇到需要用户处理的情况时会**非静默停机**：`status=halted`、退出码 1，stdout 单行 JSON 与 journal 中会给出 `needs_user`（含 `category`、`kind`、`reason`、`options`、`review_ids`）、`review_required`、`stopped_reason`、`pending_reviews` 等字段。类别白话：

- **A / `retry_exhausted`**：系统或执行问题重试后仍需确认；
- **B / `review_required`**：意图识别或人工判断待审核；
- **C / `review_required`**：需要用户确认；
- **unknown / `unknown_quarantine`**：结果不明，隔离并保持只读（后续只允许 `cleanup --dry-run`），不重放；
- **device / `device_disconnected`**：设备断开。

处理方式：不要替用户自动批准，也不要在等待确认前继续执行 `cleanup --delete` 或 `new_jobs`。向用户说明卡在哪一类，再按 `needs_user.options` 或以下入口处理：

```powershell
python -m cli inbox list --needs-review --format json
python -m cli inbox show review:<id>
python -m cli inbox dismiss review:<id> --note "用户确认的处理说明"
```

`inbox list --needs-review` 中的 `review:<id>` 是 `unread_review` 审核项（只含脱敏原因码/分类，不含聊天正文或身份明文）。`inbox dismiss review:<id>` 在用户明确说明后幂等关闭并保留审计；随后可重跑 `python -m cli auto run --serial SERIAL`。待审核项未关闭前，重跑会再次以 `review_required` 停机。

### 5.4 常见失败与原因码

| 现象 / 原因码 | 白话含义 | 下一步 |
|---|---|---|
| `.env` 缺失、`CONFIG_ERROR` | 配置没建或键值错 | 从 `.env.example` 复制并补齐，重跑只读体检 |
| `No module named cli` | 目录或虚拟环境不对 | 回仓库根目录并激活 `.venv` |
| `adb` 找不到 / 设备 `unauthorized` / `offline` / 多台 | ADB 或设备未就绪 | `adb` 找不到按第 1 步安装或核对 `ADB_PATH`；设备问题按第 2 步分支表处理，重跑 `adb devices -l` 与 `doctor check` |
| `adb.ime` 报包未注册/多个组件，或发送返回 `input_method_unavailable` / `input_method_prepare_failed` | 发送消息依赖的 ADBKeyBoard 输入法包未安装/未注册或组件不唯一 | 按第 2 步安装 ADBKeyBoard（`adb install <apk 路径>`）、核对 `.env` 的 `ADB_KEYBOARD_PACKAGE`；不需要设为默认输入法；用 `adb shell ime list -a -s` 和 `doctor check` 的 `adb.ime` 只读复检 |
| `profile_missing` / `profile_invalid` | 画像缺失或不合法 | 用 `profile` 命令或 `resume-interview` 初始化、确认，回来复检 |
| `preflight_failed` | 未读开工前的共享预检或探针失败 | 看返回的稳定原因码，修配置/画像/提示词/隐私；用 `doctor check --workflow unread-messages` 复检，不直接跑工作流 |
| `llm_http_error` / `llm_timeout` / `llm_transport_error` / `llm_probe_invalid` | 模型端点或配置有问题 | 检查 `.env` 的 `LLM_BASE_URL`/`LLM_MODEL`/`LLM_API_KEY`/`LLM_TIMEOUT_S`，再跑 `python -m cli doctor check --workflow unread-messages` |
| `device_busy` | 同一 serial 正有另一个设备 CLI 在运行 | 等它结束（进程退出会释放锁）；不会等待或抢占，不保证跨主机排他 |
| `mode_required` / `dry_run_delete_conflict` | 清理未选模式或同时选了两种 | `--dry-run` 与 `--delete` 必须且只能给一个 |
| `dry_run_unsupported` / `delete_unsupported` | 把清理模式参数给了其他工作流 | 只在 `workflow cleanup` 使用这两个参数（`auto run --dry-run` 语义见 auto 一节） |
| `serial_required` / `max_seconds_invalid` / `max_conversations_invalid` | 缺少 serial，或数值不合法 | 填上真实 `SERIAL`（来自 `adb devices -l` 第一列）；`--max-seconds` 用正整数（只有未读消息、`inbox reconcile` 与 `inbox reconcile-reply --auto-verify-sent`（单条/`--all` 批量）允许 `0` 表示无总时限（设备动作仍用有限超时））；`--max-conversations` 用正整数 |
| `database_unavailable` / `database_schema_invalid` | 既有业务库缺失或结构不符 | 先跑只读 `python -m cli doctor check`；需要本地初始化时再用 `doctor fix`；不自动迁移或覆盖，先备份再排查 |
| `insufficient_sample` | 市场分析样本为 0 或 2–19 条 | 采集更多岗位样本，或只拿 1 条做单 JD 报告 |
| `needs_user` / `review_required` / `halted` | `auto run` 需要用户处理 | 按 5.3 看类别与 `pending_reviews`，处理后再重跑 |
| `unknown` | 结果不明 | 按 5.2 停手、只读核对、不重放 |

<details>
<summary>证据与本机数据放在哪里</summary>

以下路径都在被忽略的本机目录中，不要提交；汇报时只给本机位置，不要粘贴正文或凭据。

| 位置 | 内容 |
|---|---|
| `.env`（仓库根目录） | 本机配置（含模型配置，禁止提交） |
| `data/job_agent.sqlite3` | 默认业务 SQLite 数据库（七表一视图） |
| `data/logs/` | 设备操作 trace 日志 |
| `data/inbox/` | 人工回复文本、补充答案等命令输入（自行放置，被忽略） |
| `data/profile/` | 候选事实、答案模板等 |
| `data/resume/` | 渲染出的简历 HTML 与 canonical JSON |
| `data/reports/` | 岗位市场分析报告 |
| `data/market/` | 市场抽取、画像映射缓存与运行产物 |
| `data/evals/` | 评估结果 |
| `data/acceptance/` | 本机验收证据 / 录像 |
| `llm/profile/*.local.json` | 本机画像（被忽略，只留本机） |

Inbox 的 `list` 显示的是上次同步结果，不是手机此刻的实时未读；只有 `inbox show` 会把聊天正文打印到 stdout，其他命令只显示清单或结果摘要。

</details>

## 6. 隐私、LLM 数据流与边界

### 6.1 LLM 外部数据流

- **未读 HR 工作流**会把采集到的 HR 会话消息、以及你已确认并允许回答的画像事实投影发送到 `.env` 配置的 OpenAI 兼容模型端点；开启视觉审核且需要图片时，也可能发送当前页面截图。端点的数据留存、训练、人工审阅和删除政策由服务商决定，项目不替你做同意判断或删除请求。请只选择你信任的服务商，并在使用前确认其数据处理、同意和删除政策。
- **固定合成探针**只发送预先写死的测试内容，不含业务消息、画像正文、联系人或凭据；`new-jobs` 的固定招呼不调用 LLM；`chat-shortcut` 不读业务库、不调用 LLM。
- **岗位市场分析**调用模型为岗位描述打标签和做画像映射，输入是你采集的岗位样本和已确认画像事实；缓存与报告写入忽略目录，stdout 不回显正文或画像事实。
- **画像抽取**（`profile extract`）只对人工已核验的答复调用受限 LLM 抽取待确认候选，输出不会自动写成可答事实。
- 项目不连接外部 connector，也不把本机数据转发到配置的模型端点以外的位置；所有业务数据默认留在本机被忽略目录。

### 6.2 单人单项目边界

- 同一个项目目录**只支持一个人使用**。`.env`、业务数据库、`llm/profile/` 画像、trace 日志和 `data/` 输出都是该目录的单份共享路径。
- 多人共用一台开发机时，必须各自使用独立的项目目录 / 独立 checkout（或独立副本），各自拥有独立的 `.env`、数据库、画像、日志和 `data/`。
- 不要共用同一个项目目录后用 `--profile` / `--db` 来隔离多人：这两个参数只是**同一使用者**管理多份画像/数据库的局部选项，只覆盖部分命令（例如 `new-jobs` 拒绝 `--db`，`inbox` / `cleanup` / `auto run` 也不能完整按用户切换数据）；默认画像、日志、`data/profile`、`data/resume`、`data/reports`、`data/evals` 仍是项目级路径，代码没有多人共用目录拦截。

### 6.3 公开仓库与隐私

本仓库是公开仓库。以下内容禁止提交、粘贴或外发：

- `.env`、API key、token、cookie、`Authorization` 头、私钥、数据库连接串；
- 真实用户画像（`llm/profile/*.local.json`、`llm/profile/private/**`）及真实姓名、联系方式、薪资、住址、身份信息；
- 真实 HR 聊天、真实问答、真实简历、截图、录音、公司内部信息；
- `data/` 下的数据库、日志、验收证据、真实问答语料和真实评估结果。

提交前请按 [贡献指南](../CONTRIBUTING.md) 与根目录 `AGENTS.md` 第六节检查：`git status --short`、`git diff --cached --name-only`、`git diff --cached`、`git check-ignore -v`；发现疑似隐私立即停止提交、报告路径与风险类型，**不要粘贴具体敏感值**。文档、测试和示例只使用虚构数据。

### 6.4 验收边界与平台风险

| 能力 | 当前验收状态（如实口径） |
|---|---|
| 新职位批次 | 核心流程已有真机现场运行记录并发送固定招呼；去重、预算、草稿替换等由合成合同测试覆盖；真实职位状态只作现场观察 |
| 未读 HR 工作流 | 核心主流程已有真机现场运行记录；语义分支、授权开关、审核 hold、needs_review、unknown/恢复与调度由合成合同测试和回放场景覆盖；真实 HR 回复只作现场观察 |
| 单会话回复 | 授权、目标定位、未知结果与上滑边界由合成测试覆盖；真实页面/发送路径只作现场观察 |
| 聊天顶部入口 | 入口/确认/取消/弹窗区分/unknown 不重放由合成测试覆盖；真实页面与发送路径只作现场观察 |
| 消息 Inbox | `inbox reply` 人工回复已有真机现场成功记录；`reconcile-reply --confirmed-not-sent` 与 `reconcile --all` 已有真机现场记录；`reconcile-reply --confirmed-sent`、`--auto-verify-sent`（含批量）/`auto run` 预检、草稿替换、连续回复、外部出站保护由合成合同测试覆盖（`--confirmed-sent`/自动模式均未实机）；`supplement` 属于纯本地能力 |
| 消息清理 | 正式删除已有真机现场记录（本机数据库记录保留）；模式互斥、筛选项清除/恢复、视口重叠、先审计后删除、unknown 停止/pending 保护由合成测试覆盖；真实列表覆盖与约 30 天边界只作现场观察 |
| 自动调度 | 调度、未读结果分类、重试耗尽、reconcile 预收档与停机合同由合成测试覆盖；真实未读结果只作现场观察 |
| 画像 / 简历 | 属于纯本地/离线能力（不操作手机），由本地合同测试和合成黄金集覆盖；公开示例不使用真实画像 |
| 岗位市场分析 | 属于纯本地/离线能力（不操作手机），由离线测试/合成黄金集与正式模型评估覆盖；依赖样本、画像和 LLM 配置 |
| `doctor` | 只读检查与预检，属于确定性诊断输入；不替代直连手机的设备层测试 |
| 测试体系与遗漏 | 分层验收、门禁命令、当前基线与遗漏见[测试验收体系说明](job-agent_测试验收体系_说明.md)；剩余整改见[剩余验收任务实施计划](job-agent_剩余验收任务_实施计划.md) |

- 确定性验收（合同测试、页面回放、离线合成黄金集）不冒称为“真机通过”；真实 BOSS 手机运行只作现场观察、发布冒烟或问题发现，不作为验收通过必要条件。CI 不读你的 `.env`、真实画像和数据库，缺失的测试数据会显示 `skip`（跳过）——跳过不代表通过；CI 通过也不代表本机完整回放与设备层已覆盖。
- 使用 BOSS 直聘前请自行确认适用的平台条款、自动化规则和账号要求。默认授权的回复、发简历、交换联系方式、删除动作以及新职位招呼都会产生真实平台副作用，可能带来账号状态、误操作或沟通内容风险。结果为 `unknown` 时程序不重放，但平台侧动作或记录可能已发生，项目不保证能够撤回。
- 本文与项目文档只作说明，不构成对设备操作、发送或删除的授权。

## 7. 找到更深入的文档

### 按主题查文档

| 想深入什么 | 去看 |
|---|---|
| 环境命令速查、项目总览 | [README 快速开始](../README.md#快速开始)、[README 命令一览](../README.md#命令一览) |
| Android/ADB 环境准备（电脑端安装 ADB、开发者选项与 USB 调试、ADBKeyBoard 安装与 `adb.ime`） | 本文第 1 步“电脑端安装 ADB”、第 2 步“操作步骤”与“安装 ADBKeyBoard 输入法（发送消息必需）” |
| agent / bot 的首次引导语义与默认策略 | [新用户引导说明](job-agent_新用户引导_说明.md)、[`job-agent-onboarding` skill](../skills/job-agent-onboarding/SKILL.md) |
| 定制话术、事实修正闭环、黄金集 | [黄金测试集与话术定制使用说明](job-agent_黄金测试集与话术定制_使用说明.md) |
| 画像导入、事实确认、简历 | [画像初始化与增量补充设计说明](job-agent_画像初始化与增量补充_设计说明.md)、[`resume-interview` skill](../skills/resume-interview/SKILL.md) |
| 新职位批次合同与验收 | [新职位批次实施计划](BOSS直聘_新职位批次工作流_实施计划.md) |
| 未读 HR 语义、持久化与恢复 | [未读消息工作流实施计划](BOSS直聘_未读消息工作流_实施计划.md) |
| 消息 Inbox 待办与核对 | [消息 Inbox 实施计划](BOSS直聘_消息Inbox工作流_实施计划.md) |
| 消息清理 dry-run 与删除边界 | [消息清理工作流实施计划](BOSS直聘_消息清理工作流_实施计划.md) |
| 聊天顶部入口 | [聊天顶部入口工作流实施计划](BOSS直聘_聊天顶部入口工作流_实施计划.md) |
| 自动调度 `auto plan` / `auto run` | [自动工作编排设计说明](BOSS直聘_自动工作编排_设计说明.md) |
| 岗位市场分析 | [Job Supervisor 技能实施计划](job-agent_JobSupervisor技能_实施计划.md)、[`job-supervisor` skill](../skills/job-supervisor/SKILL.md) |
| 数据库结构与 ER 图 | [数据库 Schema 设计说明](数据库_Schema_设计说明.md)、[数据库 ER 图](数据库_ER图.md) |
| `.env` 配置项与默认值 | [配置指南](../config/AGENTS.md)、[`.env.example`](../.env.example) |
| 报错与设备动作范围 | [第二层业务动作设计说明](BOSS直聘_第二层业务动作_设计说明.md) |
| 回放语料与离线门槛 | [回放语料库实施计划](job-agent_回放语料库_实施计划.md) |
| 贡献、提交前脱敏、安全检查 | [贡献指南](../CONTRIBUTING.md)、[安全说明](../SECURITY.md) |
| 维护者完整命令合同 | [CLI 模块索引](../cli/AGENTS.md)、[文档目录索引](AGENTS.md) |
| skill 同步与维护 | [Skill 管理与 Agent 配置指南](Skill管理与Agent配置指南.md) |

### 常用词速查

| 词 | 大白话 |
|---|---|
| `SERIAL` | 安卓手机设备序列号，来自 `adb devices -l` 第一列；是占位符，不要编造 |
| 副作用 | 会真实改变手机状态的操作，例如打开并消耗未读标记、发送消息、发简历、交换联系方式、删除会话 |
| `unknown` | 动作可能已发生但无法确认结果；保留现场与审计、只读核对、不重放 |
| 待办 / Inbox | 程序拿不准、留给你核对的本地清单；`list` 看摘要、`show` 看详情 |
| `review:<id>` | `unread_review` 审核项编号；只含脱敏原因/分类，不含聊天正文或身份明文 |
| 画像 | 本机资料库（`llm/profile/`）；只有你确认且 `answerable` 的事实会用于回复 HR |
| 检查点 | 工作流保存的进度，用于异常或断点续接；截图和界面 XML 不进入检查点 |
| 探针（probe） | 发给模型端点的固定合成连通性测试请求，不含业务数据或凭据 |
| 预检（preflight） | 正式开工前对配置、画像、提示词和隐私的只读检查；失败则不打开会话 |
| trace | 每步设备动作的本机日志，默认在 `data/logs/`，用于排障 |
| schema | 数据库表结构；不匹配时程序停止并报告，不自动迁移或覆盖 |
| IME | 手机输入法程序；发送消息依赖 ADBKeyBoard 输入法（`ADB_KEYBOARD_PACKAGE`，默认 `com.android.adbkeyboard`），体检只读核对配置包名是否恰好注册一个组件，不要求设为默认输入法 |
| `needs_user` / `halted` | `auto run` 需要用户处理并停机的标记；`status=halted` 时退出码 1 |

### 本文维护约定

- 本文只做面向新用户的操作索引与安全路径，不替代实现计划与代码合同；命令、参数和默认值以当前 `python -m cli ... --help`、CLI 源码和对应实施计划为准。
- 若新增、删除、改名或移动 `docs/` 文件，必须同步更新 [docs 目录索引](AGENTS.md)；若命令或默认行为变化，同步更新本文、[README](../README.md) 与相关实施计划。
- 不要在本说明中加入真实个人资料、真实聊天、截图、凭据或 `data/` 内容。
