<p align="center">
  <strong>job-agent</strong>
</p>
<h3 align="center">用 Android ADB 辅助个人求职者处理 BOSS 直聘职位与 HR 会话。</h3>

<p align="center">
  <img src="https://cdn.jsdelivr.net/gh/bin448482/job-agent@main/docs/assets/readme/hero.webp" alt="job-agent：Android 设备、HR 会话与自动化流程示意" width="880" />
</p>

job-agent 是一个在你自己电脑上运行的求职助手：它通过命令行自动完成找职位、打招呼、读 HR 消息、整理待办这些重复操作。简单说，你在终端里敲一条命令，它就拿着你连好的安卓手机去办事，每一步做了什么都会记在本地数据库里，方便你事后核对。
它用 Python 编写，靠手机的调试工具 ADB 操作安卓手机；聊天和职位记录保存在本机 SQLite 数据库（一个文件数据库，就放在项目 `data/` 目录里）。
这些流程已在真实手机上多次运行并留下现场记录：新职位批次、未读 HR、消息 Inbox 的发送与核对、消息清理的正式删除都有实际真机记录。按项目验收口径，通过与否由可重复的**确定性验收门禁**判断（设备接口合同测试、固定页面回放、直连测试手机的设备层测试与离线合成黄金集），不依赖真实手机、真实 HR 回复或真实职位状态；真实 BOSS 手机运行只作现场观察、发布冒烟或问题发现，不作为验收通过的必要条件。剩余边界与场景仍在按此口径补齐，所以还不能说所有情形都已整体通过。下面各节会写清每部分当前状态与剩余范围。

<p align="center">
  <a href="#快速开始">快速开始</a> ·
  <a href="#当前能力">当前能力</a> ·
  <a href="#消息-inbox">消息 Inbox</a> ·
  <a href="#黄金测试集提示词与回复话术">黄金测试集与话术</a> ·
  <a href="#岗位市场分析">岗位市场分析</a> ·
  <a href="#环境检查与测试">环境检查与测试</a> ·
  <a href="#回放语料库离线回归">回放语料库</a> ·
  <a href="#项目文档">项目文档</a> ·
  <a href="#边界与限制">边界与限制</a>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.13-3776AB" alt="Python 3.13" />
  <img src="https://img.shields.io/badge/Android-ADB-3DDC84" alt="Android ADB" />
  <img src="https://img.shields.io/badge/SQLite-7%20tables-003B57" alt="SQLite 七表" />
  <img src="https://img.shields.io/badge/tests-unittest-555555" alt="Python unittest" />
  <img src="https://img.shields.io/badge/status-deterministic%20acceptance%20gate-yellow" alt="验收以确定性门禁为准，场景与契约覆盖待补齐" />
</p>

> **当前状态**
>
> 验收通过以**确定性验收门禁**为准：工作流合同测试（`FakeDevice`/`ScriptedDevice` + 固定场景 + stub 模型）、固定页面解析与回放（`tests/replay/`、`scripts/replay_gate.py`）、直连测试手机的设备层测试，以及离线合成黄金集。它不依赖真实手机、真实 HR 回复、真实职位状态或模型随机输出。真实 BOSS 手机运行只作现场观察、发布冒烟与问题发现，不作为验收通过的必要条件。
>
> **已有真实手机现场运行记录**
> - 新职位批次：在真机上实际跑通并发出固定招呼。
> - 未读 HR：真机实际运行，含整批消费会话、判断意图、按授权执行和真实发送回复。
> - 消息 Inbox：人工回复真机实际发出成功并确认是新增出站消息；“结果不明”的旧记录真机核对收敛后可关闭或安全重试。
> - 消息清理：正式删除真机实际删除了超期会话，本机数据库记录保留。
>
> **待确定性验收覆盖的场景**
> - 新职位批次的身份冲突、已关闭职位、预算停手、遗留草稿替换等异常与整批所有情形。
> - 未读 HR 的全部语义分支、授权开关组合、审核 hold、`needs_review`、unknown 不重放、异常恢复，以及修复后的自动运行调度。
> - 清理的列表覆盖（顶部未证明）和最底部约 30 天的边界、小步滚动校准。
> - 单会话回复、聊天顶部入口的发送路径与完整异常情形。
> - 自动运行（`auto run`）修复后的未读优先级调度。
>
> 最近的离线更新（只在电脑上改代码和测试，不上真机）：自动运行处理未读消息之前，会先只读核对以前"结果不明"的旧记录；未读任务不再设整批时间上限；暂时无法判断 HR 说了什么的会话，先记为"待人工复核"跳过它，继续处理后面的；清理列表时改用小步滚动并保留上下一屏重叠的内容，避免漏行；确认旧回复已送达时，程序从手机聊天最底部向上与本地已保存历史比对，命中首个本地锚点即停并仅核对新增后缀，不再依赖整段视口重叠或卡片/元数据连续；未读再次采集看到此前“确认已送达”保存的已核实回复出站时，会按同键复用原记录并保留原分类和时间，不再误报冲突而暂停未读工作流，披露去重仍识别历史项目链接；岗位市场报告的网页版默认由程序模板直接生成。未读 HR 的岗位匹配改为读取本机可选偏好（`llm/profile/profile.local.json` 顶层可选 `preferences`，或可选独立覆盖 `data/preferences.json`）的优先/排除岗位偏好词项与敏感主题：命中排除词且无优先词时礼貌婉拒并跳过发简历、换微信、换电话；混合命中、配置偏好但未命中优先词或命中敏感主题时保守转人工；无本地偏好时中性安全默认不按行业岗位过滤，避免在公开代码中内置个人偏好；顶部发简历/换微信/换电话只在最终 interested、matched、无缺失事实且未跳过时执行，模型误判由通用安全护栏兜底（仅合成测试，未实机）。
> 新职位批次离线实现了：时间不够时提前停手、已关闭的职位跳过、输入框里有上次失败留下的自己打的草稿时可以安全替换；遇到“与职位要求不匹配”建议弹层时只点唯一关闭按钮并核验回到职位详情，把该职位记为跳过并继续下一个（绝不点“去补充/去完善”）；同一会话被多个重复职位映射时，前一个职位核验招呼后后续职位安全跳过，不重复开聊/发送、不触发同文新增出站歧义，已有 `send_text=unknown` 的重复职位下次扫描时跳过且保留原 unknown/审核项不重放；以前留下的“开始沟通结果不明”记录在手机仍停在该职位详情+建议弹层时，会在下次运行新职位批次时先只读核对身份并自动关闭收敛为跳过，证据不足或页面不符则保持原样暂停、不重放。新职位批次还会按同一本机可选偏好（profile.preferences 与 data/preferences.json 合并）在打开/开聊/发固定首页招呼前过滤：mismatch/uncertain 安全跳过并记 `skipped_role_mismatch`/`skipped_role_uncertain` 审计，只给 matched 偏好岗位发送首页版招呼；无偏好时中性默认不按行业岗位过滤。这些改动均只经合成测试验证，待纳入确定性场景验收，并可按需做真机观察。
> 数据库当前有七张表和一个只读视图。以前的授权来源是根据旧字段猜测补记的，不能证明是你当时在命令行里明确打开的开关；近期工作没有动过 `data/` 下的真实业务库。
> **当前验收现状（2026-12-26 本地记录）**：本机确定性门禁已通过（根 unittest 1205 收集，含 `tests/test_workflows/` 351、`tests/test_cli/` 252、`tests/test_boss_messages/` 131、`tests/test_database/` 29、`tests/test_hardening/` 23 及发现守卫 2 等；本工作树缺本机回放语料执行 1158 通过、47 个既有 corpus skip、0 失败，带语料主工作树记录 0 skip；本地与 CI 使用同一根 `python -m unittest discover -s tests -v` 入口；本机带语料回放与根 unittest 同入口为 `skipped=0 / failed=0 / coverage=complete`；三条离线合成黄金集校验通过）；直连手机设备层六项清单（R4）已基于本机脱敏证据完成并留档本机忽略目录；R5 最终验收记录已在[测试验收体系说明](docs/job-agent_测试验收体系_说明.md)本地收口，main 已推送（`7391d35` 及本记录后续提交）。R3 最新 HR 提示词与受影响的 `job-agent-onboarding`、`job-agent-quick-reference` 正式三轮评估未达既有门槛，未放宽断言/案例/门槛；**用户于 2026-12-25 明确决定记录豁免：接受未通过事实、不修复/不复跑，豁免不等同于通过、不计为通过**（失败结果与证据路径保留）。CI 已加入三条离线校验且 main 已推送，云端 Actions 实际结果仍以 GitHub 为准待确认/后续核查，因此**不宣称全部验收通过或真机通过**。完整记录见[测试验收体系说明](docs/job-agent_测试验收体系_说明.md)。
> 最新离线更新（2026-12-30，仅合成测试、未实机）：人工回复 `inbox reply` 发送成功后若恢复输入法后的 fresh reread 因页面/IME 细节或同文旧记录对齐没拿到出站证据，会用 `send_text` 自己已核验成功的最终 XML 做只读兜底并尽量直接记 sent（不重放点击/输入/发送，仍保留 unknown 边界）；若仍需人工补查，`inbox reconcile-reply` 新增 `--auto-verify-sent`（可单条或 `--all` 批量，`auto run` 进入未读前也会自动尝试），只在身份/本地历史锚点/顺序通过、新增后缀恰好一条未记录出站原文哈希与预留记录完全一致且页面明确显示 `送达`/`已读` 等送达状态时自动收敛为已发送并记录自动来源审计；发送中/失败/未读/无状态/仅草稿/多匹配/哈希或锚点冲突/预算耗尽都保持 unknown 零写库，不自动判“未发出”、不发送不重放。消息解析新增明确送达状态 `delivery_status`，未读元数据/正文词不冒充送达；独立 `tv_status` 状态行只作状态证据、不作为额外消息破坏 `send_text` 新增差分，且不跨入站/卡片附着。CLI 在 `--max-seconds 0` 无限总预算下仍给每个设备动作传有限超时，批量失败/`return_to` 异常保留已处理结果并报告剩余目标。
> 最新离线更新（2026-12-31，仅合成测试、未实机）：未读采集遇到 BOSS 聊天页上的已知“求职防骗提醒 / 谨防假offer”信息弹窗时，会先精确识别唯一标题+副标题+作用域内唯一“知道了”/已知关闭控件再自动关闭（XML 不可用、空 `<hierarchy/>` 或空层级时改用截图经受限恢复模型确认同一精确弹窗后只发一次固定安全 BACK，不按坐标点击、不点确认类按钮），重读页面确认恢复后继续同一轮采集，不再因该弹窗产生 `capture_needs_review` 转人工；空聊天页层级不再被当成普通聊天导致空视口/`identity_unavailable`/`needs_review`，弹窗正文不会当作聊天消息。未知/相似文案/按钮缺失/多候选/额外确认/附件简历确认/权限/登录/支付等弹窗一律不自动关闭并保守暂停留审计；关闭后重读若仍为 XML 失败/空层级（含 `empty_ui`）进入仅截图视觉确认路径，可由视觉 `page_restored` 确认恢复而不误记为动作未知；关闭未证实或重读仍停留弹窗/title-only/歧义页时保留已关闭标记不重复动作，`scan_list` 等恢复阶段保持原触发阶段。真实弹窗 UI/截图形态与 BACK 行为仍需后续真机复验，不声称已实机通过。
>
> 剩余验收任务与排期见 [剩余验收任务实施计划](docs/job-agent_剩余验收任务_实施计划.md)。

> **先读：外部模型数据流与隐私**
>
> 未读 HR 工作流会把采集到的 HR 会话消息和你已确认、允许回答的画像事实投影发送到 `.env` 中配置的 OpenAI 兼容端点；视觉审核开启且需要图片时，也可能发送当前页面截图。端点服务商的留存、训练、人工审阅和删除政策由服务商决定，项目不替你做同意判断或删除请求。请只选择你信任的服务商，并在使用前自行确认其数据处理、同意和删除政策。固定合成探针只发送预先写死的测试内容，不含业务消息、画像正文或凭据；新职位批次的固定招呼不调用 LLM。更多安全报告说明见 [SECURITY.md](SECURITY.md)。

<details>
<summary>第一次阅读：先看懂几个常用词</summary>

| 词 | 大白话意思 | 例子 |
|---|---|---|
| `SERIAL` | 手机的序列号，就像手机的身份证号，命令靠它认准操作哪台手机 | `adb devices -l` 输出的第一列，如虚构示例 `R5CT30XXXXXX` |
| unknown（结果不明） | 点了发送/删除，但没能确认到底成功没有 | 已点"发送"却看不到回复气泡：可能已发出，于是停手记待办，绝不重发第二次（会重复打扰 HR） |
| 待人工复核（`needs_review`） | 程序暂时判断不了这条消息是什么意思，先放着等你看，不自动回复 | 这个会话里 HR 只发了图片、没有文字 |
| 部分完成 / 覆盖未证明（`partial` / `top_not_verified`） | 这一批没跑完整，或者没法证明列表顶部/底部都看全了，不能当作全部处理干净 | 清理时列表顶部可能没证明扫全、最底部也可能还没扫到，程序会如实报告，不会假装全删完 |
| 确认未发出（`confirmed_not_sent`） | 你人工确认上次回复没发出去，程序又只读核对没有新增出站，才把"结果不明"改成这个结论 | 之后可以在同一个会话里安全重试发送 |
| 确认已发送（`confirmed_sent`） | 你人工确认上次回复已经送达，程序只读滚动到聊天底部并向上与本地已保存历史逐条比对，遇到第一条本地已有锚点即停，只把锚点之后的新增后缀当作新消息；确认新增后缀中恰好一条未记录文本出站的原文哈希与预留记录完全一致且位于目标入站之后，无多候选/哈希不符/顺序不清 | 收敛为已发送并保存唯一出站、结清待办；不重发，重复执行幂等；无锚点/证据不足/歧义保持 unknown |
| 自动只读已送达（`auto_verified_sent`） | 不用你确认，程序自己只读核对本地历史锚点/顺序、新增后缀恰好一条未记录出站原文哈希与预留记录完全一致，且页面明确显示 `送达`/`已读` 等送达状态、没有其它未记录出站或矛盾 | 自动收敛为已发送（审计区分自动核对与用户显式确认）并保存唯一出站、结清待办；发送中/失败/未读/无状态/仅草稿/多匹配/冲突都保持 unknown 零写库；不发送不重放 |
| 待办 / Inbox | 程序办不了或拿不准的事，先记下来等你看 | "发送结果不明，需要你打开手机确认一下" |
| 画像 | 你自己的本机资料库：经历、技能、薪资底线等，只有你确认过的才会被用来回复 HR | 见下方"画像初始化与简历"一节 |
| 样本池 | 已采集下来的一批岗位描述（JD）汇总，供市场分析统计 | 见"岗位市场分析"一节 |
| 确定性验收 | 用固定/合成页面夹具、`FakeDevice`/`ScriptedDevice`、固定 stub 模型与离线黄金集重复验证程序是否符合合同；不依赖真实手机/HR 的不可控输入 | 本项目正式验收口径，不把结果冒称为“真机通过” |
| 真机观察 / 冒烟 | 真的拿手机跑一遍，用于现场确认、发布冒烟或发现问题，不要求凑齐特定 HR 回复 | 发现问题会转成确定性场景夹具与修复任务，再在门禁中回归 |
| 真机设备层测试 | 直接连接测试手机，验证 ADB 设备发现、读屏/截图、点击/滑动/输入、输入法恢复、设备锁与断开重连等设备原语 | 只验证设备层合同，不依赖真实 HR 内容，不使用模拟器 |
| 副作用 | 真的会改变手机状态的操作，如发送消息、删除会话 | 只读操作（看列表、读聊天）没有副作用 |
| 检查点 | 程序跑到一半停下时存的"进度条"，下次能从这里接着跑 | 比如处理到第 3 个会话时断了，重跑不会从头再来 |

</details>

## 快速开始

> **第一次用？先看分步手册。** 零背景新用户请先读[新用户使用说明](docs/job-agent_新用户使用说明.md)（逐步命令、每步预期结果、常见失败与入口选择）；如需了解 agent / bot 首次引导语义和默认策略，见[新用户引导说明](docs/job-agent_新用户引导_说明.md)。agent / bot 第一次接触时会按 `job-agent-onboarding` skill（`skills/job-agent-onboarding/SKILL.md`）引导你，用“体检 / 未读 HR / 新职位 / 清理 / 自动运行”这类白话选项说明真实后果，不会一上来让你记内部命令名。

这节说明如何准备 Python 环境（编程语言）、连接安卓手机并运行第一条工作流。第一次阅读可先跳过带折叠标记的细节小节。

### 1. 安装运行依赖

开始前先准备好 Android/ADB 环境（逐步操作与排障见[新用户使用说明 · 1. 准备环境](docs/job-agent_新用户使用说明.md#1-准备环境)与[2. 连接安卓手机](docs/job-agent_新用户使用说明.md#2-连接安卓手机)）：

- **电脑端 ADB**：Windows 从 Android 开发者官网获取 Android SDK Platform-Tools 压缩包，解压后把 `platform-tools` 加入 `PATH`，或在仓库根目录 `.env` 把 `ADB_PATH` 设为本机 `adb.exe` 的绝对路径；Linux 用 `sudo apt install adb` 或 Platform-Tools。程序只读 `.env`，用只读 `adb version` 确认。
- **手机 USB 调试**：打开开发者选项（常见入口：设置 → 关于手机 → 连续点击版本号约 7 次；品牌菜单可能不同）并开启“USB 调试”，用支持数据传输的 USB 线连接电脑，在手机弹窗由你本人点“允许 USB 调试”；解锁、登录、系统权限授权只能你本人在手机上完成。
- **ADBKeyBoard 输入法（发送消息必需）**：从公开仓库 `https://github.com/senzhk/ADBKeyBoard` 获取 APK，连好手机后运行 `adb install <apk 路径>` 安装（占位路径换成你下载的文件）；`ADB_KEYBOARD_PACKAGE` 默认 `com.android.adbkeyboard`。不需要设为默认输入法——程序发送前临时启用/选择该包名下唯一注册组件，结束后恢复原默认输入法。用 `adb shell ime list -a -s` 或 `python -m cli doctor check` 的 `adb.ime` 项只读确认该包恰好注册一个组件（无唯一设备/ADB 不可用时 `SKIP`，包未注册或多个组件时 `ERROR`）。

在 Windows PowerShell 的仓库根目录运行（`.venv` 是项目专属的 Python 环境文件夹，装依赖用它、和系统 Python 互不干扰）：

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
Copy-Item .env.example .env
python -m cli doctor check
adb devices -l
```

确认目标设备在输出中显示为 `device`，比如（序列号为虚构示例）：

```text
List of devices attached
R5CT30XXXXXX    device
```

第一列就是下面命令里的 `SERIAL`。常见异常先这样处理，再重跑 `adb devices -l` 与只读 `python -m cli doctor check`：无输出/设备未列出是没开 USB 调试或线缆没连上，先按[新用户使用说明第 2 步](docs/job-agent_新用户使用说明.md#2-连接安卓手机)开开发者选项与 USB 调试并换数据线/USB 口；`unauthorized` 是手机还没点"允许 USB 调试"，请你在手机上点允许；`offline` 是没连上或连接不稳定，拔线重连或重新授权；多台显示 `device` 时先按第一列序列号确认目标手机是哪台，再在命令里带 `--serial SERIAL`。`SERIAL` 是第一列占位符，不要编造随机序列号；解锁、登录、系统权限只能你在手机上完成。

零背景新用户看到体检多行输出里的 `SKIP` 是“前置没满足没查、不代表通过”，`CONFIG_ERROR`/`ERROR` 先按新用户引导说明的映射修一项再重跑只读体检，不要直接跑工作流。

查看工作流命令帮助：

```powershell
python -m cli workflow --help
```

在 Linux/Ubuntu 的仓库根目录运行（先准备 Python 3.13、`venv` 模块和 Android SDK Platform-Tools；下面的 `apt` 示例适用于系统仓库提供这些包的版本）：

```bash
sudo apt update
sudo apt install python3.13 python3.13-venv adb
python3.13 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
cp .env.example .env
python -m cli doctor check
adb devices -l
```

如果发行版仓库没有 Python 3.13，请先按该发行版的文档安装 Python 3.13，再从 `python3.13 -m venv .venv` 开始。手机首次连接时需在设备上允许 USB 调试，并确认 `adb devices -l` 中目标状态为 `device`；发送消息还需要安装 ADBKeyBoard 输入法（见上文前置与[新用户使用说明第 2 步](docs/job-agent_新用户使用说明.md#2-连接安卓手机)）。

没有安卓设备也可以先走本地/合成路径：运行 `python -m unittest discover -s tests -v`（标准开发入口，已覆盖工作流与数据库测试），或运行 `python scripts/test_gate.py --manifest tests/testdata/expected_skips.json -v` 在跑同一测试集的同时核对跳过清单；阅读并修改合成黄金集，或执行不需要手机的本地 CLI 检查。确定性验收门禁包含工作流合同测试、页面回放、离线合成黄金集；真机设备层测试直接连接测试手机验证设备原语。没有手机的合成/回放结果不计为真机观察，真实 BOSS 手机运行只列为现场观察。岗位市场分析（Job Supervisor）还需要已有的岗位样本库、已确认的本机画像和有效的 LLM 配置；没有这些输入时不能生成有意义的市场报告。

### 2. 执行新职位批次

```powershell
python -m cli workflow new-jobs --serial SERIAL
```

把上面看到的序列号填进 `SERIAL`（例如 `-serial` 后面跟那串字符）。这条命令会真的操作手机上的 BOSS 应用：一轮最多处理 5 个新职位（默认配置）、发固定招呼（见下方说明），同一天最多完成 10 个。加 `--manual` 表示不等 30 分钟冷却时间直接跑，但每天上限仍有效：

```powershell
python -m cli workflow new-jobs --serial SERIAL --manual
```

如果点击“立即沟通/继续沟通”后 BOSS 弹出“与职位要求不匹配”建议弹层，程序只会点弹层右上角的关闭按钮，确认回到职位详情后把该职位记为“不匹配跳过”（`conversation_start` 记 `not_performed`、原因 `job_match_suggestion`），不发送招呼并继续处理下一个职位；“去补充/去完善”按钮不会被点击。如果新职位列表里出现多个指向同一 HR 会话的重复职位，程序会在打开、开聊或发招呼前识别该会话是否已由其它职位核验过招呼或仍在处理中，命中时记为重复跳过，不重复开聊/发送，也不触发同文新增消息歧义；即使开聊后才发现同会话已有核验招呼，也会在发送前停止并跳过，不新建 `send_text=unknown`。若旧记录已有同一会话的 `send_text=unknown`（例如重复职位触发的歧义），下次运行会识别该职位为重复并跳过，原 unknown 记录和待审核项原样保留、不重放、不阻塞其它新职位；确认根因后可显式 dismiss 审核项。如果上一次开聊结果不明（`conversation_start=unknown`）且手机现在还停在对应职位的该建议弹层，重新运行一次 `new-jobs` 命令就会自动先核对职位身份与记录、关闭弹层并把旧记录收敛为跳过，然后继续本批；若现场已不在该职位、身份不符、弹层结构不清或已有已开聊/招呼记录，则保持旧记录 unknown（不猜测、不重放、不点击），批次不会因此整体暂停，扫描到该职位时会按“待核对”跳过并继续处理其他新职位、正常发送首页版招呼。输出 JSON 会多出 `skipped_mismatch`、`skipped_duplicate`、`skipped_role_mismatch`、`skipped_role_uncertain` 与 `recovered_conversation_start` 计数；只打开和招呼命中本机可选偏好优先词（`priority`）且未命中排除词的匹配偏好岗位，未配置本地偏好时不按行业岗位过滤，明确不匹配或不确定岗位不开始沟通、不发送也不产生 unknown。

<details>
<summary>配置、默认批次参数与固定招呼</summary>

程序只读取仓库根目录的 `.env` 配置文件，不读取系统环境变量（比如把它们分开，避免两边改了互相打架）。`.env` 已被 git 忽略，别把真实密钥填进去提交。数据库和操作日志（trace）默认分别写入 `data/job_agent.sqlite3` 与 `data/logs/`。

**单人单项目边界**：同一个项目目录只归一个人使用，`.env`、业务数据库、`llm/profile/` 画像、trace 日志和 `data/` 输出都是项目级单份；多人共用一台开发机时必须各自独立的项目目录/checkout（或独立副本）和独立 `.env`/数据库/画像/日志/`data/`，不要共用同一个项目目录后靠 `--profile`/`--db` 互换数据。`--profile`/`--db` 仅是同一使用者管理多份画像/数据库的局部选项，且部分工作流不支持这些覆盖参数（例如 `new-jobs` 拒绝 `--db`）。

运行需要：Python 3.13、ADB 工具（Android SDK Platform-Tools 提供，也可在 `.env` 用 `ADB_PATH` 指定绝对路径）、一台已开启 USB 调试并允许本机调试的安卓手机，以及发送消息用的 ADBKeyBoard 输入法（`.env` 的 `ADB_KEYBOARD_PACKAGE`，默认 `com.android.adbkeyboard`，安装后不必设为默认输入法，程序发送前临时启用/选择并在结束后恢复原默认输入法）。完整安装步骤与 `adb.ime` 检查见[新用户使用说明 · 1. 准备环境](docs/job-agent_新用户使用说明.md#1-准备环境)与[2. 连接安卓手机](docs/job-agent_新用户使用说明.md#2-连接安卓手机)。`requirements.txt` 固定了作者验证过的依赖版本，避免新版依赖改了行为导致跑不通。

每个数据库旁边还会有一个检查点文件（`<业务库>.lg-checkpoints.sqlite3`），用来记录"上次跑到哪一步了"（比如处理到第几个会话），这样中途停下后重跑能接着往下走、不会重复处理。检查点里只存编号、阶段和状态，不存聊天正文和截图。

默认批次大小为 5，每日职位完成上限为 10，批次冷却为 30 分钟；可用 `BATCH_SIZE`、`DAILY_JOB_LIMIT` 和 `JOB_COOLDOWN_MINUTES` 修改。`--manual` 只跳过冷却，不跳过每日上限。

新职位批次用的是固定招呼语，不需要调用 AI 大模型，因此不需要填 `LLM_BASE_URL`、`LLM_MODEL` 或 `LLM_API_KEY`。默认招呼是“您好，我是求职者本人独立开发的求职智能体（非 BOSS 直聘官方功能），代为与您沟通，更多信息见 www.miidea.top”，明确说明这是求职者本人独立开发的第三方智能体、不是 BOSS 直聘官方或内置功能并给出个人主页；新职位招呼不附带项目实现 GitHub 链接（该链接保留在 HR 回复后的身份披露句里）；你在本机画像里填的 `new_job_greeting` 可以覆盖这句话。命令运行结束会输出一行 JSON（电脑可读的结果记录，记着这次处理了几个、成功几个）。

未读 HR 工作流要请模型读懂 HR 的话并起草回复，就需要把上面那几个 `LLM_*` 配置填好；细节见 [LLM 模块说明](llm/AGENTS.md) 和[未读工作流实施计划](docs/BOSS直聘_未读消息工作流_实施计划.md)。

可选的视觉审核策略由 `VISUAL_REVIEW_MODE` 控制（看截图让模型判断页面）：默认 `fallback` 是"程序自己看屏幕文字能确定时就不问模型，不确定时才问"；`always` 是"每次都问模型"。两种都只影响判断方式，不影响发送与否的规则。

</details>

## 当前能力

这节概括各模块能做什么，以及离线实现和真机验收的边界。表里的 B0–B4、T1–T9 是内部编号，第一次阅读看"说明"列的大白话即可，不用记编号。

| 能力 | 说明 |
|---|---|
| 安卓手机操作工具 | `actions/device/` 提供找手机、读屏幕、点击/滑动、打字和切回输入法这些基础动作。设备原语合同由工作流合成测试与直连手机的设备层验收清单覆盖（2026-12-25 六项清单已基于本机脱敏证据完成并留档本机忽略目录）；独立设备原语测试已按项目决定移除。 |
| BOSS 业务动作五件套 | B0 打开消息页等导航、B1 读当前屏幕上的职位、B2 发起沟通和发消息、B3 读会话列表和聊天、B4 删除会话。由独立合成合同测试、固定页面回放与本地评估门禁覆盖；已有真机现场运行记录，真实 BOSS 运行只作现场观察。 |
| 新职位批次 | 找新职位、跳过已经投过、重复同一会话、岗位偏好分级不匹配/不确定或情况不明的，发出固定招呼并核对有没有发出；遇到“与职位要求不匹配”建议弹层只关闭并跳过该职位；不确定的情形会停下来记账、不重试。已有真机现场运行记录；岗位偏好过滤、去重跳过（含重复职位同会话不重发）、预算停手、草稿哈希替换、建议层跳过与遗留 unknown 现场恢复等由合成合同测试覆盖，真实职位状态属现场观察而非验收前置。 |
| 未读消息自动处理 | 一条龙（图名为 LangGraph 工作流）：开工前检查配置 → 打开未读筛选 → 逐个打开会话并存聊天记录 → 请模型判断 HR 的意图（比如是否拒绝、要不要简历）→ 按你的授权发简历/换微信/换电话/回复 → 恢复筛选并收尾。已有真机现场运行记录；语义分支、授权开关、审核 hold、`needs_review`、unknown 不重放与恢复/调度由合成合同测试与回放场景覆盖，依赖真实 HR 回复的分支不作为可排期必达的验收场景。 |
| 让模型读懂 HR 的话 | 模型判断协议、合成画像和等待话术适配已接入；这一层只返回建议（比如"建议回复：……"），不碰手机、不写数据库、不发消息，发不发由外层流程决定。 |
| 消息 Inbox（本地待办箱） | 未读处理中拿不准的事（结果不明、需要人工确认等）先存成待办，你可查看、核对、补充、回复或关闭。已有真机现场运行记录；人工回复、确认未发出/已发送收敛、草稿替换、外部人工出站保护等由合成合同测试覆盖，真实发送/删除属现场观察。 |
| 画像与简历 | 建画像、导入资料、逐条确认、补充缺失事实、生成 HTML 简历，属于纯本地/离线能力（不操作手机），由本地合同测试与合成黄金集覆盖；公开示例不使用任何真实画像。 |
| 岗位市场分析（Job Supervisor） | 分析已采集岗位样本池：哪些技能要得多、你还缺什么、优先补什么，生成网页/文档报告。属于纯本地/离线能力（不操作手机），由离线测试/合成黄金集与正式模型评估覆盖；词表 v0 待你确认分类；不读真实画像正文做公开演示。 |
| 回放语料库 | 用以前保存的页面截图和文字在电脑上"重放"，检查页面解析还对不对，不连真手机、不调模型。属于确定性验收门禁的页面回放层；只证明固定页面上的解析/结构回归，不代表真实发送或删除效果。 |

<p align="center">
  <img src="https://cdn.jsdelivr.net/gh/bin448482/job-agent@main/docs/assets/readme/architecture.webp" alt="job-agent 系统架构图" width="900" />
</p>
<p align="center"><sub>命令行入口连接工作流、BOSS 业务动作、ADB 设备原语和本地数据组件。</sub></p>

### 命令一览

这张表列出常用命令及其主要影响和限制（命令写法按程序合同原样）；"副作用"指真的会发消息、删会话这类改变手机状态的操作，只读命令则不会动手机内容。比如 `cleanup --dry-run` 只是先列名单给您看，不删任何东西。

| 命令 | 作用 | 关键限制 |
|---|---|---|
| `python -m cli workflow new-jobs --serial SERIAL [--manual] [--evidence-dir DIR]` | 执行新职位批次；入口会自动核对并安全收敛遗留的 `conversation_start=unknown`，并按本机可选岗位偏好过滤岗位（未配置偏好时不按行业岗位过滤）。 | 会操作真实 BOSS 应用并可能发送招呼；`--manual` 只跳过冷却；`--evidence-dir` 保存 B1 同次点击前后证据到忽略的本机目录；岗位偏好分级明确不匹配或不确定时在打开/开始沟通/发送前安全跳过并记 `job_role_filter`，只给 matched 偏好岗位发首页版招呼；不匹配建议层只在真实职位详情/弹层识别，只点唯一 `iv_close`、记 `not_performed` 跳过并继续，成功进入聊天页后聊天卡片等通用字段不会误判建议层，继续发送首页版固定招呼并写 `send_text`/`job_completed`；同一会话已由其它职位核验或正在处理时重复职位记 `job_duplicate` 跳过、不重复开聊/发送且不产生新 unknown，既有 `send_text=unknown` 的重复职位原记录保留不重放；遗留 unknown 仅在页面/身份/结构证据充分时原子收敛，否则保持 unknown 零写库不重放（如手机停在聊天页时 decision 1545 保持 unknown），列表扫描跳过该职位并继续其它职位（不全局暂停）。岗位偏好过滤、去重跳过（含重复会话）、预算约束、草稿替换、建议层跳过/聊天页通用字段与恢复合同由合成测试覆盖；已有真机现场运行记录，真实职位状态只作现场观察。 |
| `python -m cli workflow unread-messages --serial SERIAL [--db PATH] [--max-conversations N]` | 采集并处理未读 HR 会话。 | 打开会话会消耗未读状态；五类动作默认执行，可用对应 `--no-*` 关闭；unknown 不重放；语义分支、授权、审核 hold、恢复与调度由合成合同测试/回放场景覆盖；已有真机现场运行记录，真实 HR 回复只作现场观察。 |
| `python -m cli workflow unread-reply --serial SERIAL --conversation CONVERSATION_OR_ITEM` | 按已保存目标处理单个会话。 | `--conversation` 必填；只定位当前目标，不扫列表、不补读完整历史（当前视口无 HR 文本时有界向上滚动到最近入站视口）；发送 unknown 不重放；已有合同/合成测试覆盖，真实发送路径属现场观察。 |
| `python -m cli workflow chat-shortcut --serial SERIAL --action ACTION [--expect-conversation KEY]` | 操作当前聊天的简历、联系方式入口或关闭预览；`ACTION` 为 `resume`、`confirm-resume`、`wechat`、`confirm-wechat`、`phone`、`confirm-phone` 或 `cancel`。 | 设备操作；`--expect-conversation` 用于关闭预览后的会话核对；入口/确认/取消与点击次数、unknown 不重放由合成测试覆盖，真实页面属现场观察。 |
| `python -m cli inbox list --needs-review --format json` / `python -m cli inbox show ITEM --format json` | 查看本地 Inbox 清单或正文。 | 显示上次同步结果，不代表手机实时未读；只有 show 向 stdout 输出聊天正文。 |
| `python -m cli inbox reconcile --all --serial SERIAL` | 只读核对并收敛顶部入口 unknown（resume/wechat/phone）与对应 discovery/followup/graph_action。 | 不发送、不删除；单目标取证有 90 秒上限，证据不足保持 pending；真机已成功收敛旧 `unknown_action`（收敛为 `not_performed`/`dismissed`，对应待办关闭、保留历史）。 |
| `python -m cli inbox supplement [--item ITEM] [--format text|json]` / `python -m cli inbox supplement --item ITEM --answers-file data/inbox/answers.json` | 导出待补充问题，或回写已确认答案。 | 纯本地操作；不发送消息、不结清待办；答案未确认时保持 `needs_human`。 |
| `python -m cli inbox dismiss ITEM --reason "无需继续处理"` | 关闭指定待办。 | 只处理指定 item；也支持 `--followup-id N` 指定单个 pending 主键。 |
| `python -m cli inbox verify ITEM --serial SERIAL` / `python -m cli inbox verify --all --serial SERIAL` | 在设备上核对 Inbox 待办。 | 证据不足时保持 pending；受同机设备锁约束。 |
| `python -m cli inbox reply ITEM --text-file data/inbox/reply.txt --serial SERIAL [--confirmed-replace-draft]` | 发送单条人工原文回复。 | 文件原文及换行保持不变；回复面向整个会话，不要求绑定特定入站消息，可连续多次调用；每次重新核对会话身份与最新尾部、只发送一次，unknown 不重放；默认输入框有未知草稿时 `draft_present` 零触碰，仅在用户显式确认 `--confirmed-replace-draft` 且只读 verify 观察到草稿哈希、发送前草稿仍精确未变时清空重输（只记哈希不记正文）；已有真机现场运行记录，草稿替换入口有离线合成合同测试覆盖。 |
| `python -m cli inbox reconcile-reply ITEM --decision-id N --serial SERIAL --confirmed-not-sent` | 用户人工确认某次回复未发出后收敛对应 unknown 预占。 | 必须显式确认且经设备只读核对无未记录出站；只收敛 unknown 为 `not_performed`/`confirmed_not_sent`，保留历史，随后可用同一会话重试；真机已验证收敛后同会话重试发送成功。 |
| `python -m cli inbox reconcile-reply ITEM --decision-id N --serial SERIAL --confirmed-sent` | 用户人工确认某次回复已送达后收敛对应 unknown 预占。 | 与 `--confirmed-not-sent`、`--auto-verify-sent` 三选一且必须显式给一个；只读滚动到聊天底部，从最新文本气泡向上与本地 `hr_messages` 已保存历史逐条比对，命中第一条本地已有锚点即停，仅核对锚点之后到最底部的新增后缀（忽略卡片/日期/送达等非消息上下文，不依赖固定滑动距离/步长/次数）。要求指定目标 HR 入站存在于本地历史/证据且不晚于锚点，新增后缀中恰好一条未记录文本出站的原文哈希与 `reply_sha256` 精确一致且位于目标入站之后；通过后原子收敛 `performed`/`sent`、保存唯一出站并关闭待办。无锚点/目标缺失或不符/多候选/哈希不符/顺序或锚点冲突/预算耗尽/身份异常均保持 unknown 零写库并返回稳定 blocked 原因，不发送不重放；重复执行返回 `already_closed`。仅合成测试，未实机复验。 |
| `python -m cli inbox reconcile-reply ITEM --decision-id N --serial SERIAL --auto-verify-sent`（或 `--all --auto-verify-sent`） | 自动只读核对已送达人工回复并收敛 unknown 预占（无需用户确认；`auto run` 预检也会尝试）。 | 复用本地历史锚点/新增后缀与唯一原文哈希匹配合同，额外要求页面明确 `送达`/`已读` 等送达状态且新增后缀无其它未记录出站或矛盾；成功记 `resolution=auto_verified_sent`/`sent_verification_source=auto_readonly` 并保存唯一出站、结清待办，重复单条返回 `already_closed`；发送中/失败/未读/无状态/仅草稿/多匹配/哈希或锚点冲突/身份异常/预算耗尽保持 unknown 零写库，不自动 `confirmed_not_sent`、不发送不重放；自动单条/批量 `--max-seconds 0` 表示整批无总时限但每个设备动作仍使用有限超时，逐项失败/`return_to` 失败继续其它项并报告剩余目标。仅合成测试，未实机复验。 |
| `python -m cli query jobs [--pending] [--limit N] [--platform PLATFORM] [--db PATH]` | 只读查询已采集职位。 | 不修改业务库。 |
| `python -m cli profile init`, `python -m cli profile import`, `python -m cli profile apply`, `python -m cli profile render`, `python -m cli profile pending`, `python -m cli profile extract` | 初始化、导入、确认、渲染或补充画像。 | 纯本地；导入/抽取候选须经显式确认，未确认内容不转为可答事实。 |
| `python -m cli workflow cleanup --serial SERIAL --dry-run` / `python -m cli workflow cleanup --serial SERIAL --delete` | 扫描或正式清理超期手机端会话。 | 必须明确二选一；dry-run 只读，delete 有删除副作用；先核验未筛选状态并审计，unknown 停止，保留本地记录；已有真机现场运行记录；覆盖/视口重叠、停止条件与审计合同由合成测试覆盖，真实列表覆盖与约 30 天边界属现场观察项。 |
| `python -m cli doctor check` / `python -m cli doctor fix` / `python -m cli doctor {status,adb,database,workflow}` | 检查环境、执行支持的本地初始化，或诊断 ADB、数据库和工作流。 | 未读检查默认共享预检和合成 LLM 探针，可用 `--no-probe-llm` 关闭；其他检查仅在显式 `--probe-llm` 时启用，fix 不接受该选项。检查属于确定性验收/诊断输入，不替代真机设备层验收。 |
| `python -m cli auto plan` / `python -m cli auto run --serial SERIAL` | 生成只读调度建议，或启动 supervisor。 | plan 不执行任务；run 先只读 reconcile，再无总时效运行未读；未读未完成（含覆盖未证明）保持最高优先级并有界重试，耗尽后 halted 停机，不转去低优先级清理/新职位；新职位和清理仍受各自预算约束。调度分支由 `test_cli/test_auto.py` 等合成合同测试覆盖；真机运行仅作现场观察。 |
| `python -m cli market analyze` / `python -m cli market html-verify` | 对岗位样本池执行只读分析，或校验外部 agent 生成的 HTML 报告。 | 纯本地/离线能力（不操作手机），由 `tests/test_market/` 与离线合成黄金集覆盖；结果写入本机忽略目录；HTML 默认由程序模板确定性生成（`--html-style default`），显式 `agent`/`model` 才改用外部 agent 或 CLI 模型；画像映射缓存按画像/词表版本和事实内容寻址，可用 `--refresh-profile-map` 刷新。 |

`auto run`（自动按优先级依次跑：未读 → 新职位 → 清理）会在处理未读之前，先只读核对以前"结果不明"的旧记录；未读任务不设整批时间上限，想停可随时中断命令。`new-jobs` 与 `cleanup` 仍有各自的时间预算和超时上限。`python -m cli workflow --help` 会列出所有工作流命令及其参数。

## 未读 HR 工作流

这节说明未读消息是怎么被一条条处理的：哪些动作默认就会执行、哪些需要你授权，以及出问题时怎么停手保现场。举个例子：HR 发来"请把简历发我"，程序会判断意图、按授权发简历、再回复一句话，全部记账；如果发送结果不明，就生成待办等你核对，不会再发第二遍。

<details>
<summary>入口、授权与风险</summary>

运行入口：

```powershell
python -m cli workflow unread-messages --serial SERIAL
python -m cli workflow unread-messages --serial SERIAL --no-authorize-replies
python -m cli workflow unread-messages --serial SERIAL --no-authorize-delete-rejected
```

打开未读会话本身就会消耗手机端的"未读"标记（点开就不再显示未读了），所以程序默认把五类动作都打开：回复文字、发简历、换微信、换电话，以及对明确拒绝的会话删掉手机端会话。每类都能用对应的 `--no-*` 开关单独关掉（比如 `--no-authorize-replies` 表示只判断不回复）；关掉的动作只做判断和记账，不真的执行。注意：默认执行已有真机实际运行记录（含真实发送回复）；关闭开关的无授权模式也已有真机运行记录（只判断、未发送，结果 `partial / conversation_limit_reached`），但各组合和完整情形尚未全部验收；第一次仍建议先关掉发送类开关观察。

正式流程（图名为 LangGraph 工作流）一步步做：先检查配置能不能用 → 打开 BOSS 并核对当前页面 → 点"未读"筛选 → 循环处理会话（打开、把聊天存进本地库、请模型判断意图、按授权执行顶部动作和回复）→ 出错时尝试一次有限恢复 → 恢复筛选并结束。

<p align="center">
  <img src="https://cdn.jsdelivr.net/gh/bin448482/job-agent@main/docs/assets/readme/unread-workflow.webp" alt="未读 HR 持久化工作流图" width="900" />
</p>
<p align="center"><sub>可恢复的审核 hold 与 unknown 保留证据并回到列表继续；不确定副作用不重放。</sub></p>

每次发送（或点顶部按钮）之前，程序先在本地记一笔"进行中"（代码里叫 `inflight`），再动手。动手后如果结果不明（unknown，比如页面卡住没回显），它会停下来生成一条待办，等后续只读核对，绝不自动再送一次——因为第一次可能其实已经成功了，重发会重复打扰 HR。只有能证明"什么都没发生"的失败（例如还没点就发现页面不对），才允许恢复后重试一次。

删除只针对手机端被明确拒绝的会话，本机数据库里的记录仍保留，每次尝试都会记账备查。聊天里的内嵌小卡片和真的弹窗会分开识别，不会把卡片当弹窗点确认。

顶部三个按钮（发简历/换微信/换电话）先看屏幕文字标签：当前能点就点最多一次，已经请求过或已完成的跳过；标签找不准时才截图请模型看。三项联合审核是"停手"信号（hold）：整体没通过时三项都不点、不降级放行，记下这个会话就回列表处理下一个；只有页面/设备本身不可用时才暂停整批。三个动作做完后会再核对一遍状态，请模型复核最多重试一次；仍确认不了就记待办回列表，不重放点击。

如果页面和联系人身份都读得出来、但审核没通过：这个会话的发现记录和已读到的部分聊天先存着，不写正式消息、不发送，记账后回列表处理下一个。只有页面/身份都读不出来时才暂停整批。

如果采集结果本身没法判断（例如这个会话里 HR 只发了图片、没有文字，或根本没有 HR 的文字消息）：存下已观察到的部分，标记为"待人工复核"（`needs_review`），不写正式消息，然后继续处理后面的未读会话，不整批停下。

有个固定确认句的特例：如果模型判断"需要人工"（`intent=needs_human`）、原因只有附件/联系方式这一类、原模式是没回复或待人工，且你至少开了一个顶部动作（发简历/换微信/换电话）开关，程序可直接用固定句“简历已经发您了，方便的话我们可以进一步沟通。”，不要求顶部动作已经成功。若还涉及薪资、面试、档期、信息不全或可疑请求，仍转人工、不会自动发这句。

拒绝删除结果为 unknown 时写入 `unknown_delete` 待办，只读返回消息列表；筛选状态可确认时继续，否则暂停，绝不二次删除。恢复断点因身份无法唯一定位时，记 `not_performed` 并回到新扫描，不阻塞后续会话；审计失败仍暂停。

模型配置只从本机 `.env` 读取。未读的两个入口在真正打开会话之前，会先做一次开工检查：配置填没填对、画像文件在不在、提示词文件是否完整、隐私设置是否合规，再发一条不含你任何聊天内容的假消息测试接口通不通（这叫"探针"）。任何一项失败都会直接停下并给出原因码（`preflight_failed`），不会打开会话消耗未读状态。

</details>

## 单会话回复

这节说明如何只处理一个已保存的 HR 会话，以及它返回哪些结果。

<details>
<summary>定位、发送与输出字段</summary>

`--conversation` 必填，接受精确 `conversation_key` 或 Inbox `item_id`，且目标会话必须已保存到业务库。目标模式不应用未读筛选、不扫描消息列表、不补读聊天历史；按已保存引用打开指定会话，允许会话已读。非明确拒绝时依次处理发简历、换微信、换电话，再按语义草稿回复；明确拒绝时跳过顶部动作并进入默认开启的拒绝删除分支。

单会话模式的回复、简历、微信、电话动作默认开启，可分别用 `--no-authorize-replies`、`--no-authorize-resume`、`--no-authorize-wechat`、`--no-authorize-phone` 关闭；拒绝删除也有 `--no-authorize-delete-rejected` 开关。单会话入口已有部分真机运行/观察记录；关闭开关的模式已有一次真机运行（只判断、未发送，返回 `no_reply` 即没有可发内容）；默认授权下的发送路径与完整异常情形仍待验收。

身份披露（在回复末尾注明“我是求职者本人独立开发的求职智能体（非 BOSS 直聘官方功能），代为与您沟通。项目实现：https://github.com/bin448482/job-agent”那类说明）：程序会检查该会话已记录/已核实的出站消息，只有从未发送过完整披露句（含项目实现 GitHub 链接）时才在回复末尾追加一次；如果历史出站里已经有该披露句或项目链接，后续回复不会重复追加；本次草稿里模型又写了披露句时也会按历史状态去重（首次只保留一次，历史已披露则不再重复发送）。新职位招呼只带个人主页 `www.miidea.top`，不算已发项目链接。不知道历史状态时按现有安全合同保守当作“还没披露”处理一次；默认句会明确说明是求职者本人独立开发、非 BOSS 直聘官方功能并附项目实现链接，避免被误解为平台内置能力。如果模型判断这次需要人工（`intent=needs_human`）、原因只有附件/联系方式两类、原模式是没回复或待人工（`none`/`human_review`），且你至少开了简历/微信/电话中的一个开关，程序可以用固定确认句“简历已经发您了，方便的话我们可以进一步沟通。”——不用等顶部动作真的成功；未披露时同样在该固定句后追加画像披露句。若还涉及薪资、面试、档期、信息不全或可疑请求，仍转人工处理、不会自动发这句。

运行结束会往屏幕输出一行 JSON 结果（电脑可读的记录），例如（省略了次要字段）：

```json
{"status":"sent","reason":"...","intent":"interested","actions":{"resume":"performed","wechat":"skipped","phone":"skipped","reply":"performed"}}
```

初学者先看 `status` 即可：`sent` 已发送、`no_reply` 没回复（比如判断不发）、`not_found` 没找到该会话、`blocked` 被拦下、`unknown` 结果不明；`actions` 四项分别表示发简历、换微信、换电话、回复各自的结果（`performed` 已执行、`not_performed` 未执行、`unknown` 不明、`skipped` 跳过）。其余字段（`response_mode` 回复模式、`conversation_key` 会话编号、`message_key` 消息编号、`phase_timings` 各阶段耗时等）供排障时查看。发送前会核对还是同一个聊天；同一条 HR 消息已有成功回复时不重复发，已有未决记录时直接拦下。

</details>

## 消息 Inbox

这节说明本地待办如何同步、核对、补充和回复。

<details>
<summary>清单、正文、补充与设备操作</summary>

先通过 `workflow unread-messages` 把未读会话同步下来，Inbox 里看到的就是上次同步的结果，不代表手机现在实时的未读数。查看类命令（`list/show/dismiss`）只读本机数据库，不碰手机、不调模型；只有 `show` 会把聊天正文打到屏幕上，其他命令只显示清单或结果摘要（敏感内容会遮掉）。操作手机的命令返回状态和计数，退出码含义：0 = 做完了，2 = 参数/配置填错了，1 = 失败或结果不明——脚本可以用它判断下一步做什么。完整扫描后确认"找不到（missing）/有多个像的（ambiguous）"也算核对完成；范围不够、被拦下或结果不明时保持待办状态。

`supplement`（补充资料）分两步：先把待办对应的人工问题导出成文件，你填完答案并确认后，再导入写回画像。例如 HR 问"几年经验？"，你确认答案"3 年后端经验"后，它会被记成一条已确认事实；没确认的答案不会被拿去回答 HR（保持 `needs_human` 待人工状态）。答案文件格式示例：`{"answers":[{"fact_id":"years_experience","text":"...","confirmed":true}]}`。补充只改本机资料，不发消息，也不关闭待办——待办还要用 `reply` 回复或 `dismiss` 关闭。

`reply`（人工回复）命令本身就是授权：文件里的原文和换行原样发送，不追加身份说明、发送前不二次确认，空白文本会被拒绝。发送前会重新核对目标还是那条 HR 消息，只发一次；成功后这条待办标记为已回复，更早的同会话待办标记为已过期；结果不明则保留待办和记录、不重发。如果已经有人回复过、或还有未决动作，会提示先核对并拦下发送；`dismiss`（关闭待办）仍可用于人工收尾。输入框里已有非空草稿且无法确认来历时，默认仍按 `draft_present` 拒绝且不触碰输入框；只有用户确认草稿不是本人留下、明确给出 `--confirmed-replace-draft` 时，才会在 verify 只读观察到草稿哈希且发送前哈希仍一致的前提下清空后重发（只记录哈希审计，不记录/输出草稿正文；期间草稿变化、消失或输入后 freshness 哈希不符都会拒绝）。

所有 CLI 设备工作流按去除首尾空白后的 serial 共用同机 OS 文件锁，覆盖 verify/reply/unread-messages/unread-reply/cleanup/new-jobs/chat-shortcut。锁被占用时立即返回 `device_busy`，不等待、不抢占；进程退出自动释放。该锁不保证跨主机排他。`verify/reply` 支持 `--max-seconds`（默认 90 秒）。清理会跳过有 pending 待办的会话，并保留精确 pending 匹配和历史同联系人保守保护；Inbox 实现仍使用现有七表，不做数据库迁移。

已有真机现场运行记录：`inbox reply` 人工回复实际发送成功并核验为新增出站、归档 completed；`inbox reply --confirmed-replace-draft` 已有离线和合成合同测试覆盖；`inbox reconcile-reply --confirmed-not-sent` 真机现场验证收敛 unknown 后同会话重试发送成功；`inbox reconcile-reply --confirmed-sent` 与 `--auto-verify-sent`（含 `--all` 批量及 `auto run` 预检）为离线合成实现与合同测试覆盖（含底部向上本地历史锚点比对、仅新增后缀核对、明确送达状态门槛、大卡片/变长消息/无锚点/目标缺失或冲突/多候选/哈希不符/顺序不清/预算耗尽与幂等回归，未实机复验）；发送后 `send_text` 最终 XML 只读兜底同为离线合成合同测试覆盖；`inbox reconcile --all` 真机现场成功收敛旧的 `unknown_action`（收敛为 `not_performed`/`dismissed`，对应待办关闭、保留历史）。其余边界由 `tests/test_workflows/test_inbox_reply_flow.py` 等合成合同测试覆盖，真实发送/删除只作现场观察。`supplement` 的纯本地问题导出和已确认答案回写属于本地/离线能力，由本地测试覆盖。

</details>

## 消息清理

这节说明 dry-run 扫描与正式删除批次的差别和停止条件。

<details>
<summary>清理模式与保留范围</summary>

必须显式选择且只选择一个模式：

```powershell
python -m cli workflow cleanup --serial SERIAL --dry-run
python -m cli workflow cleanup --serial SERIAL --delete
```

`--dry-run` 是"先看名单"：只读扫描、统计符合条件的会话，不删任何东西。`--delete` 才真删：先确认当前没套用任何筛选并记账，再逐个删除，遇到结果不明立即停手，删完保持未筛选状态。删除只删手机端的会话，本机数据库记录保留。比如保留期默认 7 天（`MESSAGE_CLEANUP_DAYS=7`，按"现在往前数满 7×24 小时"精确计算），只有早于这个时间点的 HR 会话才可能被删。

清理时列表要上下滚动找会话：程序一次只挪一小步，并保证相邻两屏有重叠（好比看长页面时上下多留一屏重复内容，避免漏行）；这个滚动量还没在真机上校准。`--delete` 已真机实际执行并成功删除超期会话（本机数据库记录保留）；但整批仍可能返回 `partial / top_not_verified`（列表顶部覆盖未证明），列表最底部约 30 天的边界也还没证明到底，完整扫描覆盖尚未全量验收。

</details>

## 画像初始化与简历

这节说明如何在本机建立画像候选、人工确认事实并生成简历。

<details>
<summary>纯本地画像命令与确认规则</summary>

换人时可用纯本地 `profile` 命令初始化画像：

```powershell
python -m cli profile init --profile llm/profile/alice.local.json --disclosure "我是求职者本人独立开发的求职智能体（非 BOSS 直聘官方功能），代为与您沟通。项目实现：https://github.com/bin448482/job-agent" --salary-floor-k 20
python -m cli profile import --from data/resume-input.md --profile llm/profile/alice.local.json --out data/profile/candidates.json
python -m cli profile apply --candidates data/profile/candidates.json --confirm-ids imp_xxx --profile llm/profile/alice.local.json
python -m cli profile render --profile llm/profile/alice.local.json --template modern
python -m cli profile pending --db data/alice.sqlite3 --profile llm/profile/alice.local.json
python -m cli profile extract --db data/alice.sqlite3 --profile llm/profile/alice.local.json
```

整个流程是"先整理、你确认、才生效"：`import` 把你的简历文字读进来，整理成一堆"待确认"的候选事实（此时还不会被使用）；`apply` 用 `--confirm-ids` 勾选确认哪些可信，确认后才变成可以拿来回答 HR 的事实，没确认的保持待人工状态。`extract` 是从你已核验过的问答里再抽取候选，同样要经 `apply` 确认才生效。程序默认读 `llm/profile/profile.local.json`。

**单人单项目边界**：同一个项目目录只支持一个人使用，不支持两个人共用同一个项目目录。多人共用一台开发机时，必须各自使用独立的项目目录/独立 checkout（或独立副本），各自拥有独立的 `.env`、业务数据库、`llm/profile/` 画像、trace 日志和 `data/` 输出，不要在同一个项目目录里通过参数互换数据。`--profile`/`--db` 只是同一使用者管理多份画像/数据库的局部选项，不是多人共用目录的隔离方案：当前代码中 `.env` 只有一份且含模型配置，`new-jobs` 拒绝 `--db`，`inbox`/`cleanup`/`auto run` 等也不能完整按用户切换数据，默认画像、日志、`data/profile`、`data/resume`、`data/reports`、`data/evals` 仍是项目级共享路径。

设计与实现记录见[画像初始化与增量补充设计说明](docs/job-agent_画像初始化与增量补充_设计说明.md)。

</details>

## 黄金测试集、提示词与回复话术

新用户按“配置 `.env` 与模型 → 建立并确认本机画像/简历 → 定制画像话术字段 → 离线自测 → 小范围真机观察”推进。未读工作流启动前会检查配置、画像和提示词，并发送不含业务数据的合成探针；`doctor check --workflow unread-messages` 默认执行探针，可用 `--no-probe-llm` 只做本地预检。只有已确认的 `answerable` 事实会用于个人事实回复。

| 你要了解的事 | 入口与边界 |
|---|---|
| 三层黄金集 | HR 决策：`tests/testdata/hr_reply_golden.json` / `evals/promptfoo`；市场管线：`tests/testdata/market_golden.json` / `evals/market`；skill 指令：`evals/skills/<skill_id>/cases.json`。离线校验不调模型；正式评估按各自 README 运行并可能调用模型。 |
| 普通用户可改项 | 优先改本机画像的 `new_job_greeting`、`identity.disclosure`、已确认 facts、`keeps_contact` 和简历展示顺序/模板。运行模式 `VISUAL_REVIEW_MODE` 与五类 `--no-authorize-*` 只控制审核策略或副作用，不是话术。 |
| 话术来源 | 新职位招呼来自 `new_job_greeting`（默认句含个人主页 www.miidea.top，不含 GitHub 项目链接）；未读回复由模型按已确认事实起草，程序按同会话历史出站只追加一次披露句（首次未发送时追加，历史已含披露句/项目链接则不重复；默认句含项目实现 GitHub 链接）；等待话术走独立 `holding_message`（历史已披露时发送前去掉重复披露，并拒绝冒号/逗号/破折号/省略号结尾或无下文引导语等残句，必要时回退固定安全等待句）；仅在 `needs_human` 且原因单一为附件/联系方式、模式为 `none`/`human_review`、至少一个顶部动作获授权且非 `skip_top_actions` 时可生成固定确认句（无须动作已执行，按历史状态追加一次披露）。 |
| 复验顺序 | 对应 `validate_offline.py` → `python -m unittest discover -s tests -q` → doctor 探针 → 需要时正式三轮评估 → 可选真机观察。根 discover 一个入口已覆盖工作流与数据库测试。以上确定性门禁结果不冒称为“真机通过”；真实手机运行只作现场观察。 |

日常事实修正走[人工回复与画像事实闭环](docs/job-agent_黄金测试集与话术定制_使用说明.md#路线-a人工回复并修正事实)：用 Inbox 核对、补充或人工原文回复，再把已核实答案抽取为候选，经 `profile apply --confirm-ids` 确认后才影响后续草稿。重复出现的系统性话术错误走[维护者黄金集与提示词闭环](docs/job-agent_黄金测试集与话术定制_使用说明.md#路线-b维护者修正黄金集与提示词)，用纯合成案例复现、递增提示词版本并复跑离线校验和三轮评估。

完整步骤、约束和命令见[黄金测试集与话术定制使用说明](docs/job-agent_黄金测试集与话术定制_使用说明.md)。离线黄金集/校验是确定性验收门禁的组成部分，但不冒称为“真机通过”；也没有自动学习或自动改写提示词机制。

## 岗位市场分析

Job Supervisor 只读分析你已采集的岗位样本和本机已确认画像，回答三个问题：市场上要什么技能、你已经能证明什么、还缺什么。举个例子（示意数字）：样本里 100 个岗位有 40 个提到"后端接口"，但你的画像里没有对应的已确认证据，报告就会把它列入"优先补强"，并提示你去核对经历或补材料。

报告包含需求分布、技能常一起出现的组合、时间变化，以及差距表和简历调整方向。统计和优先级由程序算（同样输入永远得到同样结果）；AI 模型只负责两件事：给每份岗位描述打标签、把你的经历对应到标签上。某个岗位打标签失败时，它不计入标签次数，但仍留在样本总数里并报告失败数，避免"只报喜不报忧"。报告只代表你采集到的这批样本，不代表整个市场。

<p align="center">
  <img src="https://cdn.jsdelivr.net/gh/bin448482/job-agent@main/docs/assets/readme/market-report.webp" alt="Job Supervisor 岗位市场报告页首屏（虚构样本演示）" width="900" />
</p>
<p align="center"><sub>市场报告页首屏（虚构样本演示）：封面显示样本规模、抽取成功/失败与出现最多的标签；默认 HTML 由程序模板确定性生成（`--html-style default`），不调用模型生成页面，同时输出 Markdown 报告。</sub></p>

运行入口（默认数据库与画像路径来自本机配置，结果写入被忽略的 `data/reports/`）：

```powershell
python -m cli market analyze --title-contains 后端 --since 2026-09-01 --profile llm/profile/profile.local.json
```

可选 `--db`、`--platform boss|liepin`、`--until`、`--location-contains`、`--max-jobs`、`--out`。标签抽取和画像映射的结果会缓存下来（存到本机文件），下次内容没变就直接复用，省时间也省模型调用；内容变了会自动重算，`--refresh-extractions`/`--refresh-profile-map` 是强制重算开关。详细合同见[Job Supervisor 技能实施计划](docs/job-agent_JobSupervisor技能_实施计划.md)。

## 环境检查与测试

这节列出本机诊断、静态检查和自动化测试命令，以及它们不能证明什么。

只读检查本机配置、ADB、设备和项目环境：

```powershell
python -m cli doctor check --json
python -m cli doctor fix
```

在安装了 `requirements-dev.txt` 的项目 `.venv` 后运行静态检查和测试：

```powershell
python -m ruff check .
python scripts/sync_skills.py --check
python -m unittest discover -s tests -v
python scripts/test_gate.py --manifest tests/testdata/expected_skips.json -v
python -m unittest discover -s tests/test_hardening -v
```

Ruff 是代码风格检查工具（查缩进、未用变量之类），版本由 `requirements-dev.txt` 固定为 `ruff==0.17.7`，规则在 `pyproject.toml` 里；运行前先在 `.venv` 里装好开发依赖。`python -m unittest discover -s tests -v` 仍是标准开发入口，一个入口已覆盖 `tests/test_workflows/`、`tests/test_cli/`、`tests/test_boss_messages/`、`tests/test_database/`、`tests/test_hardening/`、`tests/test_scripts/` 等全部测试子目录（`tests/test_test_discovery.py` 守卫要求含 `test_*.py` 的子目录具备 `__init__.py` 并断言根发现可到达 database/workflows），无需另跑工作流或 CLI 专项；`tests/test_hardening` 的 23 个纯合成加固测试另在 CI tests job 显式运行一次。当前本工作树基线为 1383 收集、1336 通过、47 个缺本机回放语料 skip、0 失败。`scripts/test_gate.py` 用一次 unittest 运行执行同一测试集并做 skip 清单守卫：本地带本机 `data/` 语料时用非 strict，允许实际跳过数少于清单（含 0 skip），但未登记/新增 skip、原因变化仍会非零退出；无本机语料的 CI 使用 `python scripts/test_gate.py --manifest tests/testdata/expected_skips.json --strict-manifest -v`，要求实际 skip 集合与 `tests/testdata/expected_skips.json` 的固定测试 id/原因精确相等（清单项缺失、新增或原因变化都失败），不会把 skip 当作通过。CI 是"代码传到 GitHub 后自动跑一遍检查"：每次 push 和 pull request（请求合并）都会自动跑 Ruff 与只读 `python scripts/sync_skills.py --check`（skill 三副本一致性）、公开隐私 lint（`python scripts/check_public_privacy.py`，只查公开路径/忽略规则）、密钥扫描（gitleaks，防止把密码传上去）、单元测试两套系统（Ubuntu、Windows，根测试经 strict skip 清单守卫运行同一根 discovery 测试集，并含合成 hardening 层与三条不读 `.env`、不联网的离线合成黄金集校验：`evals/promptfoo/validate_offline.py`、`evals/market/validate_offline.py`、`evals/skills/validate_offline.py`）；CI 不读你的 `.env`、真实画像、真实偏好和数据库，缺测试数据（录像语料）的用例会显示 skip（跳过）——跳过不算通过，只是这次没测，且必须与固定清单一致。CI 不运行本机 `replay_gate.py`，也不能替代本机完整回放与直连手机设备层。

doctor 检查、自动测试和 CI 都在电脑上跑，不碰真实 BOSS 流程，是确定性验收门禁的组成部分；它们不能替代直连测试手机的设备层测试，也不冒称为真机通过。真机只读检查可以用 `adb version`、`adb devices -l` 看设备在不在；真实 BOSS 手机运行只作现场观察、发布冒烟或问题发现，不作为验收通过必要条件。设备操作日志（trace）写在本机被忽略的 `data/` 目录，记录每步做了什么，方便排障。完整测试体系和当前遗漏见 [测试验收体系说明](docs/job-agent_测试验收体系_说明.md)。

## 回放语料库（离线回归）

这节说明"页面录像回放"能验证什么、需要哪些本机录像，以及当前做到哪一步。

`data/acceptance/` 里保存了以前在真机上录下的页面证据（每页一张截图 + 一份屏幕文字 + 当时屏幕状态）。这些证据整理成目录（catalog）后，可以在电脑上反复重放：假装还站在那个页面，检查程序的解析（认页面、找按钮）和只读动作还对不对，完全不连手机、不调模型、不改数据库。它是确定性验收门禁的页面解析/回放层；只证明固定页面上的解析与结构回归，不代表真实发送、删除或输入法效果。

日常回放、提交门禁和全量测试：

```powershell
python scripts/replay_gate.py
python scripts/install_git_hooks.py
python scripts/replay_gate.py --full
```

本地提交钩子（pre-commit）只在你这台电脑生效：当你暂存的代码涉及手机页面动作（`actions/boss/`）或回放测试（`tests/replay/`）时，提交前自动先跑一遍上述门禁（录像回放检查），不通过就拦下提交；临时确需跳过可用 `git commit --no-verify`。加入新录像后要重建目录：

```powershell
python -m tests.replay.build_catalog
```

让新帧进入严格断言前，按维护者已批准的视觉预筛数据流审核：

```powershell
python -m tests.replay.prescreen --limit 60
python -m tests.replay.prescreen --write-audit-sheet data/analysis/replay/audit-sheet.md
python -m tests.replay.prescreen --promote-audited --sample-size 24 --errors 0
```

<details>
<summary>语料状态、门槛和已知限制</summary>

阶段 0–2、M4 迁移、视觉预筛与 P1 真机补录已实施；阶段 2 完成判据达成。阶段 3 门槛不满足，不实施；阶段 4 暂缓。新增语料预筛每批最多 60 次模型调用；三方一致才标为 `llm_screened`。人工抽检通过后，升格样本须至少占 10% 且不少于 10 帧，错误率不高于 2%，否则拒绝且不改 catalog。

录像和目录都在被忽略的 `data/` 下（不能提交，含真实页面）。刚克隆的项目没有这些录像，回放测试会直接 skip（跳过）；录像缺文件、目录损坏、或只剩落单的页面文字文件时也会跳过，并标明"覆盖不完整"——跳过只代表没测到，不代表通过。回放和钩子属于确定性验收门禁的页面回放层；真实 BOSS 上的发送、删除、耗时和输入法只作现场观察，不作为验收通过前置。本机带 `data/` 语料的回放门禁无 skip（`skipped=0`、`failed=0`、`coverage=complete`；`--full` 与根 `unittest discover -s tests` 同入口，当前基线 1383 收集），dialog 候选用例由自包含合成严格 dialog 夹具覆盖；本工作树无本机语料，根 unittest 为 1383 收集、1336 通过、47 skip、0 失败。新克隆或 CI 没有 `data/` 语料时，依赖本机语料的用例仍会显式 skip（环境边界，不代表覆盖通过，且必须与 `tests/testdata/expected_skips.json` 的固定 skip 清单一致，未登记新增 skip 会被 `scripts/test_gate.py` 拦截），且 CI 不运行 `replay_gate`，也不替代本机语料回放与直连手机设备层。详见 [测试验收体系说明](docs/job-agent_测试验收体系_说明.md)。

新录像每页需要四个配套文件：`<phase>-ui.xml`（页面文字结构）、`<phase>-screen.png`（截图）、`<phase>-foreground.json`（当时在哪个页面）和含 `screen_size`（屏幕尺寸）的 `<phase>.json`。重建目录时会按 `frame_id`（每页的编号）保留已有标签。

</details>

## 项目文档

这节按主题列出更详细的说明文档，想深入某一块时点进去看。

| 文档 | 内容 |
|---|---|
| [新用户使用说明](docs/job-agent_新用户使用说明.md) | 零背景新用户分步操作手册：准备环境（含电脑端 ADB 安装/`ADB_PATH`、手机开发者选项与 USB 调试、ADBKeyBoard 安装与 `adb.ime`）、连接手机、只读体检、运行第一条工作流、看懂输出/待办/unknown、隐私与验收边界及文档导航。 |
| [新用户引导说明](docs/job-agent_新用户引导_说明.md) | 零背景新用户首次接触、默认策略、各工作流真实边界、手机断开与 unknown、隐私数据流和执行后汇报，与 `job-agent-onboarding` skill 同一套语义。 |
| [BOSS 业务动作设计](docs/BOSS直聘_第二层业务动作_设计说明.md) | BOSS 导航、职位读取、沟通发送、未读会话和清理动作的设计与接口范围。 |
| [新职位批次实施计划](docs/BOSS直聘_新职位批次工作流_实施计划.md) | 新职位合同、实现状态、实机证据和未完成项。 |
| [未读消息工作流实施计划](docs/BOSS直聘_未读消息工作流_实施计划.md) | 未读 HR 语义决策、持久化工作流合同、合成评估和阶段状态。 |
| [消息 Inbox 实施计划](docs/BOSS直聘_消息Inbox工作流_实施计划.md) | 本地待办、设备核对、人工回复、清理保护与当前验收状态。 |
| [消息清理工作流实施计划](docs/BOSS直聘_消息清理工作流_实施计划.md) | dry-run 与正式删除的合同、审计、恢复及待确认边界。 |
| [自动工作编排设计说明](docs/BOSS直聘_自动工作编排_设计说明.md) | `auto plan` 调度建议与 `auto run` 执行边界。 |
| [聊天顶部入口工作流](docs/BOSS直聘_聊天顶部入口工作流_实施计划.md) | 当前会话中的发简历、交换联系方式和取消预览操作。 |
| [画像初始化与增量补充设计说明](docs/job-agent_画像初始化与增量补充_设计说明.md) | 画像初始化、候选事实确认和运行期缺失事实补充。 |
| [黄金测试集与话术定制使用说明](docs/job-agent_黄金测试集与话术定制_使用说明.md) | 新用户画像定制、HR 回复闭环、合成黄金集入口与复验边界。 |
| [Job Supervisor 技能实施计划](docs/job-agent_JobSupervisor技能_实施计划.md) | 样本池岗位需求分析、个人差距分析及当前阶段状态。 |
| [回放语料库实施计划](docs/job-agent_回放语料库_实施计划.md) | 离线语料构建、回放门禁、阶段状态和未覆盖范围。 |
| [测试验收体系说明](docs/job-agent_测试验收体系_说明.md) | 确定性验收分层、门禁命令、当前基线、覆盖矩阵、已知遗漏与最终验收记录（2026-12-25 本机，含 R3 未达门槛并按用户决定记录豁免、CI 云端待确认）。 |
| [剩余验收任务实施计划](docs/job-agent_剩余验收任务_实施计划.md) | 剩余问题实施方案、执行状态与顺序（R1/R2/R4 完成，R3 正式评估未达门槛已按用户决定记录豁免，R5 本地收口并已推送 main、CI 云端待确认）。 |
| [Skill 管理与 Agent 配置指南](docs/Skill管理与Agent配置指南.md) | skill 入口、同步副本和维护流程。 |
| [数据库 ER 图](docs/数据库_ER图.md) | 当前 SQLite 业务库的实体关系概览。 |
| [数据库 Schema 设计说明](docs/数据库_Schema_设计说明.md) | 表结构、索引、视图及迁移边界。 |
| [配置说明](config/AGENTS.md) | `.env` 配置项及校验约束。 |
| [贡献指南](CONTRIBUTING.md) | 本地开发检查、CI 口径和公开仓库脱敏规范。 |

项目自身使用 [MIT License](LICENSE)。仓库内 vendored 第三方组件（例如 [`offer-toolkit`](skills/resume-interview/references/vendor/offer-toolkit/LICENSE)）保留各自的许可文件；项目根目录的 MIT 许可不替代这些许可。

## 边界与限制

这节汇总设备读取范围、待补验的边界和公开仓库的数据边界。

- 职位读取受当前可见页面限制，不保证取得完整职位描述。
- 猎聘业务动作和跨平台批次尚未实现。
- 新职位批次：核心流程已有真机现场运行记录（含发送固定招呼）；去重跳过（含同一会话重复职位与既有 unknown 重复职位跳过）、预算停手、草稿替换、不匹配建议层跳过与遗留 unknown 现场恢复等由合成合同测试覆盖；真实职位状态（如恰好出现已关闭/身份冲突职位）只作现场观察，不列为可排期必达验收任务。
- 未读 HR：核心主流程已有真机现场运行记录（含整批消费会话、语义判断、按授权真实发送回复）；语义分支、授权开关、审核 hold、`needs_review`、unknown 不重放、异常恢复和自动调度由合成合同测试/回放场景覆盖。依赖真实 HR 回复内容的分支不作验收前置；最新 HR 提示词与受影响 skill 正式评估（2026-12-25 已执行三轮但未达既有门槛；用户于 2026-12-25 明确决定记录豁免：接受未通过事实、不修复/不复跑，豁免不等同于通过、不计为通过；失败结果与证据路径保留）、CI 云端 Actions 结果（main 已推送，`7391d35` 及本记录后续提交；云端实际结果仍以 GitHub 为准待确认/后续核查）与本机回放覆盖边界（最终验收记录已于 2026-12-25 本地收口，不宣称全部验收通过或真机通过）见 [测试验收体系说明](docs/job-agent_测试验收体系_说明.md)；直连手机设备层六项清单已于 2026-12-25 基于本机脱敏证据完成并留档本机忽略目录（不依赖真实 HR 内容）。
- 消息 Inbox：人工回复已有真机现场发出并确认记录；确认“未发出”后核对收敛并安全重试以及旧记录核对收敛已有真机现场记录；草稿替换、连续人工回复、外部人工出站保护、发送后 `send_text` 最终 XML 只读兜底、`--confirmed-sent`/`--auto-verify-sent`（单条与批量）及 `auto run` 回复预检等由合成合同测试覆盖。
- 消息清理：正式删除已有真机现场运行记录（本机数据库记录保留）；模式互斥、清除/恢复筛选、视口重叠、先审计后删除、unknown 停止和 pending 保护由合成合同测试覆盖；真实列表顶部覆盖与约 30 天边界只作现场观察。
- 单会话回复、聊天顶部入口与自动运行：入口、授权、异常与调度分支由合成合同测试/合成回放覆盖；真实发送路径与页面状态只作现场观察。
- `auto run` 的未读任务不设整批时间上限，但处理前会先只读核对以前"结果不明"的旧记录；未读返回未完成（如列表覆盖未证明）时会保持未读优先并有界重试，耗尽后明确停机，不会转去执行清理删除或新职位。新职位若剩余时间不足 60 秒，会在打开职位前停手，不沟通、不发送。上述规则由合成合同测试覆盖，真实运行只作现场观察。
- Inbox 显示的是上次同步的结果，不是手机此刻的实时未读；单会话回复只处理指定那一个已保存的会话，不会顺手打开别的会话、也不会往前补读历史聊天。
- 确定性验收（合同/回放/离线黄金集）不冒称为“真机通过”；发送、删除、操作耗时、输入法和真实页面变化只作真机现场观察，发现问题转成场景夹具与修复任务。当前剩余问题与收口步骤见 [剩余验收任务实施计划](docs/job-agent_剩余验收任务_实施计划.md)。
- 正式数据库迁移没有在 `data/` 下真实业务库执行；数据库第一、二批只在代码和临时库验证。
- `.env`、真实画像、真实聊天、凭据、数据库和 trace 仅留在本机忽略目录，禁止提交。
- 使用 BOSS 直聘前请自行确认适用的平台条款、自动化规则和账号要求。默认授权的回复、发简历、交换联系方式和删除动作都会产生真实平台副作用，可能带来账号状态、误操作或沟通内容风险；请先核对命令参数和本地审计。结果为 `unknown` 时程序不会重放，但平台侧动作或记录可能已经发生，项目不保证能够撤回或消除其影响。
- 外部 LLM 端点的留存、训练和删除行为由服务商决定；发送 HR 会话、已确认画像或可选截图前，用户应自行确认服务商可信度、必要同意和删除路径。

贡献前请阅读[贡献指南](CONTRIBUTING.md)，了解本地检查与公开仓库脱敏要求。
