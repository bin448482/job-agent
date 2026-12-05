# actions/boss/ 目录指南

## 目录职责

承载 BOSS 直聘业务动作；复用绑定的 `device` 公共接口，不实现任意 ADB、工作流引擎、模型决策或持久化业务库。导入路径为 `actions.boss`。

## 当前结构

- `__init__.py`：导出 B0/B1/B3 facade 类型、职位/会话数据、共享列表页和结构化错误。
- `types.py`：定义页面状态、动作错误、来源/目标枚举及B1/B3共享的泛型 `ListPage[T]`。
- `actions.py`：薄 `BossActions` facade；统一分配 BOSS operation ID、总预算和 trace，公开 B0/B1/B3 动作。
- `navigation.py`：保守页面识别、按当前 XML 定位列表入口、共享截止时间与 trace 父子关联；只支持 B0 已验证过合成数据的分支。
- `jobs.py`：B1职位列表/详情的当前视口读取、身份重定位和有限详情滚动；不声称完整JD。
- `messages.py`：B3会话筛选/列表及当前聊天视口读取；区分系统通知和unknown，未实现发送。
- `AGENTS.md`：本目录职责与文件索引。
- `CLAUDE.md`：仅通过 `@AGENTS.md` 引用本指南。

## 公共合同

`BossActions(device)` 接受已绑定的 `AndroidAdbDevice`；可选关键字 `boss_package` 指定识别的 BOSS 包名，默认 `com.hpbr.bosszhipin`。B0公开 `inspect_page/enter_app/open_messages(*, timeout_s)`、`open_jobs(source, *, timeout_s)`、`return_to(target, *, timeout_s)`；B1公开 `read_job_list(*, timeout_s)`、`scroll_jobs(direction, *, timeout_s)`、`open_job(ref, *, timeout_s)`、`read_job_detail(*, timeout_s)`；B3公开 `set_conversation_filter(mode, *, timeout_s)`、`read_conversation_list(*, timeout_s)`、`scroll_conversations(direction, *, timeout_s)`、`open_conversation(ref, *, timeout_s)`、`read_conversation(*, timeout_s)`、`scroll_conversation(direction, *, timeout_s)`。调用方提供每次动作共享的总预算。所有模块helper首参为 `actions`，使用关键字 `deadline` 和 `operation_id`；职位与会话列表共享 `types.ListPage[T]`。滚动方向按内容解释，`down` 表示浏览后续内容并执行手势上滑。`open_jobs` 来源为 `new_notice`、`new_tab`、`recommended`；来源必须返回实际值，不将推荐列表称为新职位。

## 真机校准（2026-12-05）

- 消息列表按 `recyclerView + tv_name + tv_time_v2/tv_msg` 行结构识别；筛选面板未展开时看不到“未读/已读”。
- 聊天页按 `ChatRoomActivity` 识别；真机没有“发送”文字按钮，发送控件可能无文字。
- `set_conversation_filter` 接受枚举（all/unread/read）或当前版本实际标签；真机标签为“全部/新招呼/仅沟通/有交换”，且节点不暴露 selected/checked，选中状态只能靠列表变化或标注 `filter_selection_unverified`。
- 聊天身份核对优先使用显式会话 ID；无 ID 时用联系人（可选公司，简称/全称互含容忍），不把聊天中其他职位卡当作身份冲突。
- 职位卡片标题会带 `&@` 徽标、招聘者带“· 角色”，已规范化；列表公司简称与详情全称互含时不算身份冲突。
- 底部导航点击偶发被页面过渡吞掉：等待 3 秒未变化时重新读取层级并只补一次同样点击，仍失败则 `navigation_not_confirmed`。

## 验证方式与限制

根目录运行 `python -m unittest discover -s tests -v`。当前离线覆盖：B0 14个方法/25个场景、B1 8个方法/15个场景、B3 15个方法/28个场景；所有场景均为合成XML或mock，未操作手机。B0只支持 `recommended` 职位来源；`new_notice` 和 `new_tab` 显式抛出 reason=`source_unverified`。B1返回当前职位视口与partial详情；B3只读当前会话/聊天视口，未实现发送或自动回复。B3打开会话后还需聊天头部身份核对；缺失或不符会报告可能副作用。B0/B1/B3页面标记、资源ID、选择器及动作效果均待实机核验。页面变化后重新读取；不盲目重放点击或滚动动作。
