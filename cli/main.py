"""解析项目 CLI 参数并分派 doctor、query、inbox 和 workflow 子命令。"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

from config import ConfigError, Settings, load_settings
from ._output import emit_json

def doctor_command(args: argparse.Namespace) -> int:
    """Load and execute the doctor diagnostic handler only when requested."""
    from .commands.doctor import doctor_command as handler

    return handler(args)


def query_command(args: argparse.Namespace) -> int:
    """Load and execute the database query handler only when requested."""
    from .commands.query import query_command as handler

    return handler(args)


def workflow_command(args: argparse.Namespace) -> int:
    """Load and execute a workflow handler only when a workflow is requested."""
    from .commands.workflow import workflow_command as handler

    return handler(args)


def inbox_command(args: argparse.Namespace) -> int:
    """仅在请求 Inbox 时加载本地清单、详情与关闭处理器。"""
    from .commands.inbox import inbox_command as handler

    return handler(args)


def profile_command(args: argparse.Namespace) -> int:
    """仅在请求画像命令时加载本地画像处理器。"""
    from .commands.profile import profile_command as handler

    return handler(args)


def market_command(args: argparse.Namespace) -> int:
    """Load and execute the deterministic Job Supervisor market analyzer."""
    from .commands.market import market_command as handler

    return handler(args)


def auto_command(args: argparse.Namespace) -> int:
    """Load and execute the read-only auto scheduler plan handler."""
    from .commands.auto import auto_command as handler

    return handler(args)


def run_doctor(*args: object, **kwargs: object) -> int:
    """Load and execute the environment doctor without importing workflow handlers."""
    from .commands.doctor import run_doctor as handler

    return handler(*args, **kwargs)


def _make_parser(settings: Settings | None = None) -> argparse.ArgumentParser:
    """构建 doctor、query、inbox 和 workflow 的命令参数解析器。"""

    settings = settings or Settings()
    parser = argparse.ArgumentParser(
        prog="python -m cli",
        description="job-agent 命令行工具",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    subparsers = parser.add_subparsers(dest="command", help="子命令")

    # doctor：check/fix 为环境检查修复（main）；status/adb/database/workflow 为诊断（feat）
    doctor_parser = subparsers.add_parser("doctor", help="检查/修复本地环境或诊断 ADB/数据库/工作流")
    doctor_parser.add_argument(
        "subcommand",
        nargs="?",
        default="status",
        choices=["status", "adb", "database", "workflow", "check", "fix"],
        help="check/fix 检查修复；status/adb/database/workflow 诊断（默认：status）",
    )
    doctor_parser.add_argument(
        "--format",
        choices=["text", "json"],
        default="text",
        help="输出格式（默认：text）",
    )
    doctor_parser.add_argument("--json", action="store_true", dest="json_output", help="check/fix 输出稳定 JSON 契约")
    doctor_parser.add_argument("--profile", default=None, help="check/fix 共享预检的画像 JSON 路径（默认 llm/profile/profile.local.json）")
    doctor_parser.add_argument(
        "--probe-llm", action=argparse.BooleanOptionalAction, default=None,
        help="doctor check 合成 LLM 连通性探针；指定 unread-messages 默认开启，--no-probe-llm 关闭",
    )
    doctor_parser.add_argument(
        "--workflow",
        choices=["unread-messages"],
        help="附加指定工作流的共享启动预检；fix 仅初始化该工作流缺失的模板",
    )

    # query
    query_parser = subparsers.add_parser("query", help="数据查询工具")
    query_subparsers = query_parser.add_subparsers(dest="subcommand", help="查询类型")

    jobs_parser = query_subparsers.add_parser("jobs", help="查询职位")
    jobs_parser.add_argument("--pending", action="store_true", help="仅显示待处理职位")
    jobs_parser.add_argument("--limit", type=int, default=10, help="结果数限制（默认：10）")
    jobs_parser.add_argument("--platform", help="按平台过滤")
    jobs_parser.add_argument("--format", choices=["text", "json"], default="text", help="输出格式")
    jobs_parser.add_argument("--db", default=settings.db_path, help="数据库路径（默认读取 .env 的 DB_PATH）")
    jobs_parser.set_defaults(subcommand="jobs", handler=query_command)

    query_parser.set_defaults(handler=query_command)

    # inbox：本地查询与关闭不依赖设备、模型配置或发送授权。
    inbox_parser = subparsers.add_parser("inbox", help="查看本地消息收件箱或关闭具体待办")
    inbox_subparsers = inbox_parser.add_subparsers(dest="subcommand", required=True)
    inbox_list = inbox_subparsers.add_parser("list", help="列出所有已采集会话，不含正文")
    inbox_list.add_argument("--status", help="按展示状态过滤")
    inbox_list.add_argument("--needs-review", action="store_true", help="仅显示待人工处理状态")
    inbox_list.add_argument("--since", help="最后观察时间下界（ISO 时间，包含边界）")
    inbox_list.add_argument("--limit", help="最多返回的会话数（正整数；默认全部）")
    inbox_list.add_argument("--run", help="按采集运行 operation_id 过滤")
    inbox_list.add_argument("--format", choices=["text", "json"], default="text", help="输出表格或单行 JSON")
    inbox_list.set_defaults(handler=inbox_command)
    inbox_show = inbox_subparsers.add_parser("show", help="显示正文详情及当前披露配置（stdout 正文例外）")
    inbox_show.add_argument("item", help="精确 item_id 或 conversation_key")
    inbox_show.add_argument("--profile", help="画像 JSON 路径（默认 llm/profile/profile.local.json）")
    inbox_show.add_argument("--format", choices=["text", "json"], default="text", help="输出详情或单行 JSON（含正文）")
    inbox_show.set_defaults(handler=inbox_command)
    inbox_dismiss = inbox_subparsers.add_parser("dismiss", help="关闭选定的具体待办，保留原因审计")
    inbox_dismiss.add_argument("item", nargs="?", help="精确 item_id 或 conversation_key，不接受展示组")
    inbox_dismiss.add_argument("--followup-id", type=int,
                               help="按待办主键精确关闭；省略 item 时使用")
    inbox_dismiss.add_argument("--reason", "--note", dest="reason", required=True,
                               help="关闭原因，仅写本地审计")
    inbox_dismiss.set_defaults(handler=inbox_command)
    inbox_supplement = inbox_subparsers.add_parser("supplement", help="导出 HR 补充问题或回写已确认答案")
    inbox_supplement.add_argument("--item", help="精确 item_id 或 conversation_key；省略时处理全部 pending")
    inbox_supplement.add_argument("--format", choices=["text", "json"], default="text", help="问题清单格式")
    inbox_supplement.add_argument("--profile", help="画像 JSON 路径（默认 llm/profile/profile.local.json）")
    inbox_supplement.add_argument("--answers-file", help="用户确认后的补充答案 JSON 文件")
    inbox_supplement.add_argument("--resume-json", help="canonical ResumeData JSON 输出路径")
    inbox_supplement.set_defaults(handler=inbox_command)
    for subcommand in ("verify", "reply"):
        command = inbox_subparsers.add_parser(subcommand, help="核对设备会话" if subcommand == "verify" else "发送一条原文人工答复")
        command.add_argument("item", nargs="?", help="精确 item_id 或 conversation_key")
        command.add_argument("--serial", help="绑定 Android 设备 serial")
        command.add_argument("--max-seconds", default="90", help="本次总预算秒数（默认 90）")
        if subcommand == "verify":
            command.add_argument("--all", action="store_true", help="串行核对所有 pending 待办会话")
        else:
            command.add_argument("--text-file", help="UTF-8 原文回复文件，保留换行")
            command.add_argument(
                "--confirmed-replace-draft", action="store_true", default=False,
                help=(
                    "用户已明确确认当前输入框已有草稿不是本人留下并同意清空后重发；"
                    "仅在只读 verify 观察到该草稿且发送前哈希仍一致时替换，"
                    "草稿变化/消失/变为其它草稿仍拒绝；默认关闭，不读取环境变量或自动推断"
                ),
            )
        command.set_defaults(handler=inbox_command)

    inbox_reconcile = inbox_subparsers.add_parser(
        "reconcile", help="只读核对 reconcile 的 unknown 恢复并收敛记录",
    )
    inbox_reconcile.add_argument("item", nargs="?", help="精确 item_id 或 conversation_key")
    inbox_reconcile.add_argument("--all", action="store_true", help="串行核对所有 reconcile 待办")
    inbox_reconcile.add_argument("--serial", help="绑定 Android 设备 serial")
    inbox_reconcile.add_argument("--max-seconds", default="90", help="本次总预算秒数（默认 90）")
    inbox_reconcile.set_defaults(handler=inbox_command)

    inbox_reconcile_reply = inbox_subparsers.add_parser(
        "reconcile-reply",
        help="用户显式确认或自动只读核对后，收敛 unknown 人工回复预占",
    )
    inbox_reconcile_reply.add_argument(
        "item", nargs="?",
        help="精确 item_id 或 conversation_key（自动 --all 批量模式省略）",
    )
    inbox_reconcile_reply.add_argument(
        "--decision-id", type=int, help="待收敛的 hr_followup_reply 决定 ID",
    )
    inbox_reconcile_reply.add_argument("--serial", help="绑定 Android 设备 serial")
    inbox_reconcile_reply.add_argument(
        "--confirmed-not-sent", action="store_true",
        help=(
            "用户已明确人工确认该次回复未发出（与 --confirmed-sent、--auto-verify-sent "
            "三选一，必填，不能自动推断）"
        ),
    )
    inbox_reconcile_reply.add_argument(
        "--confirmed-sent", action="store_true",
        help=(
            "用户已明确人工确认该次回复已送达；仅从聊天底部向上比对本地已保存历史，"
            "命中首条锚点即停并核对新增后缀中唯一原文哈希匹配且位于目标入站之后的"
            "未记录文本出站，才收敛为已发送（与 --confirmed-not-sent、--auto-verify-sent "
            "三选一，必填，不能自动推断）"
        ),
    )
    inbox_reconcile_reply.add_argument(
        "--auto-verify-sent", action="store_true",
        help=(
            "自动只读核对已送达/已读状态并收敛为已发送，无需用户确认；要求会话身份、"
            "本地历史锚点与顺序通过、新增后缀恰好一条未记录出站原文哈希匹配且页面明确"
            "显示送达/已读，失败保持 unknown 零写库；不发送不重放；可与 --all 连用批量"
            "核对全部 unknown 人工回复"
        ),
    )
    inbox_reconcile_reply.add_argument(
        "--all", action="store_true",
        help="仅与 --auto-verify-sent 连用：串行自动只读核对全部 unknown 人工回复预占",
    )
    inbox_reconcile_reply.add_argument(
        "--max-seconds", default="90",
        help=(
            "本次只读核对总预算秒数（默认 90）；自动模式（--auto-verify-sent 单条或 --all 批量）"
            "传 0 表示整批无限总预算，但每个设备动作仍使用有限超时且不传 inf"
        ),
    )
    inbox_reconcile_reply.set_defaults(handler=inbox_command)

    # profile：纯本地画像初始化、导入、确认写回、渲染与待补汇总，不调用模型或设备。
    profile_parser = subparsers.add_parser("profile", help="本地画像初始化与增量补充")
    profile_subparsers = profile_parser.add_subparsers(dest="subcommand", required=True)
    profile_init = profile_subparsers.add_parser("init", help="从模板创建空事实画像")
    profile_init.add_argument("--profile", help="画像 JSON 路径（默认 llm/profile/profile.local.json）")
    profile_init.add_argument("--disclosure", help="身份披露文本（默认用模板值）")
    profile_init.add_argument("--greeting", help="新职位固定招呼覆盖句")
    profile_init.add_argument("--keeps-contact", action=argparse.BooleanOptionalAction, default=None,
                               help="招聘方拒绝后是否保留回复草稿（默认 false）")
    profile_init.add_argument("--salary-floor-k", type=int, default=None, help="薪资底线（单位千，正整数）")
    profile_init.set_defaults(handler=profile_command)
    profile_import = profile_subparsers.add_parser("import", help="将简历文本或 ResumeData JSON 规范为候选")
    profile_import.add_argument("--from", dest="from_file", required=True, help="Markdown/文本或 ResumeData JSON 文件")
    profile_import.add_argument("--format", choices=["auto", "markdown", "resume-json"], default="auto", help="输入格式（默认按扩展名）")
    profile_import.add_argument("--profile", help="现有画像路径（仅统计冲突，不自动合并）")
    profile_import.add_argument("--out", help="候选 JSON 输出路径（默认 data/profile/import-<时间>.json）")
    profile_import.set_defaults(handler=profile_command)
    profile_apply = profile_subparsers.add_parser("apply", help="将已确认候选写回画像")
    profile_apply.add_argument("--candidates", required=True, help="候选 ResumeData JSON 文件")
    apply_group = profile_apply.add_mutually_exclusive_group()
    apply_group.add_argument("--confirm-ids", help="逗号分隔的确认事实 ID")
    apply_group.add_argument("--confirm-all", action="store_true", help="确认候选中的全部事实")
    profile_apply.add_argument("--profile", help="画像 JSON 路径（默认 llm/profile/profile.local.json）")
    profile_apply.add_argument("--resume-json", help="canonical ResumeData JSON 输出路径")
    profile_apply.set_defaults(handler=profile_command)
    profile_render = profile_subparsers.add_parser("render", help="生成派生简历 HTML 与 canonical JSON")
    profile_render.add_argument("--profile", help="画像 JSON 路径（默认 llm/profile/profile.local.json）")
    profile_render.add_argument("--template", default="default", help="版式 default/timeline/modern（默认 default）")
    profile_render.add_argument("--out", help="输出目录（默认 data/resume）")
    profile_render.set_defaults(handler=profile_command)
    profile_pending = profile_subparsers.add_parser("pending", help="汇总待补事实并写出回写模板")
    profile_pending.add_argument("--db", default=None, help="业务库路径（默认读取 .env 的 DB_PATH）")
    profile_pending.add_argument("--item", help="精确 item_id 或 conversation_key；省略时汇总全部 pending")
    profile_pending.add_argument("--profile", help="画像 JSON 路径（默认 llm/profile/profile.local.json）")
    profile_pending.add_argument("--out", help="模板输出路径（默认 data/profile/pending-<时间>.json）")
    profile_pending.add_argument("--format", choices=["text", "json"], default="json", help="输出格式（默认 json，始终单行 JSON）")
    profile_pending.set_defaults(handler=profile_command)
    profile_extract = profile_subparsers.add_parser("extract", help="从人工已核验答复抽取待确认候选（不写画像）")
    profile_extract.add_argument("--db", default=None, help="业务库路径（默认读取 .env 的 DB_PATH）")
    profile_extract.add_argument("--profile", help="画像 JSON 路径（默认 llm/profile/profile.local.json）")
    profile_extract.add_argument("--limit", type=int, default=10, help="本次最多处理的已核验答复数（默认 10）")
    profile_extract.add_argument("--out", help="完整候选快照输出路径（默认 data/profile/candidates-extract.json）")
    profile_extract.add_argument("--ledger", help="已处理台账路径（默认 data/profile/extracted-ledger.json）")
    profile_extract.set_defaults(handler=profile_command)

    # market：只读选择岗位语料，输出本机忽略目录下的确定性分析报告。
    market_parser = subparsers.add_parser("market", help="样本池市场分析")
    market_subparsers = market_parser.add_subparsers(dest="subcommand", required=True)
    market_analyze = market_subparsers.add_parser("analyze", help="分析已采集岗位样本与画像差距")
    market_analyze.add_argument("--db", default=None, help="既有岗位数据库路径（默认 .env 的 DB_PATH）")
    market_analyze.add_argument("--profile", default=None, help="本机画像 JSON 路径（默认 llm/profile/profile.local.json）")
    market_analyze.add_argument("--title-contains", action="append", default=[], metavar="TEXT", help="标题关键词，可重复")
    market_analyze.add_argument("--platform", choices=["boss", "liepin"], help="按采集平台筛选")
    market_analyze.add_argument("--since", help="first_seen_at 起始 ISO 日期/时间")
    market_analyze.add_argument("--until", help="first_seen_at 结束 ISO 日期/时间")
    market_analyze.add_argument("--location-contains", help="按地域文本筛选")
    market_analyze.add_argument("--max-jobs", type=int, help="最多使用的职位数")
    market_analyze.add_argument("--out", help="报告输出目录（默认 data/reports）")
    market_analyze.add_argument("--refresh-extractions", action="store_true", help="忽略持久抽取缓存并重新抽取")
    market_analyze.add_argument("--refresh-profile-map", action="store_true", help="忽略画像映射缓存并重新生成")
    market_analyze.add_argument("--probe-llm", action="store_true", help="先发送一次固定合成 LLM 连通性探针")
    market_analyze.add_argument("--html-style", choices=["agent", "model", "default"], default="default",
                                help="HTML 页面来源：default 用程序模板（默认）、agent 交外部 agent 生成、model 由 CLI 调模型")
    market_analyze.set_defaults(handler=market_command)
    market_verify = market_subparsers.add_parser("html-verify", help="校验外部 agent 生成的市场报告页面")
    market_verify.add_argument("--brief", required=True, help="analyze 写出的 *.brief.json 路径")
    market_verify.add_argument("--html", required=True, help="待校验的 HTML 文件路径")
    market_verify.set_defaults(handler=market_command)

    # auto：只读计算下一步动作，不执行设备或业务副作用。
    auto_parser = subparsers.add_parser("auto", help="自动工作调度（只读 dry-run）")
    auto_subparsers = auto_parser.add_subparsers(dest="subcommand", required=True)
    auto_plan = auto_subparsers.add_parser("plan", help="计算下一步建议，不执行任务")
    auto_plan.add_argument("--serial", help="绑定的 Android 设备 serial；--device-available=auto 时必填")
    auto_plan.add_argument("--db", default=None, help="既有业务库路径（默认 .env 的 DB_PATH）")
    auto_plan.add_argument(
        "--unread-pending", type=int, default=0,
        help="最近一次扫描发现的未读会话数（默认 0）",
    )
    auto_plan.add_argument(
        "--device-available", choices=["auto", "yes", "no"], default="auto",
        help="设备可用性；auto 只读查询 adb devices",
    )
    auto_plan.add_argument(
        "--cleanup-due", choices=["auto", "yes", "no"], default="auto",
        help="清理是否到期；auto 按最近一次 message_cleanup 结束时间计算",
    )
    auto_plan.add_argument("--format", choices=["json", "text"], default="json", help="输出格式（默认 json）")
    auto_plan.set_defaults(subcommand="plan", handler=auto_command)
    auto_run = auto_subparsers.add_parser("run", help="手动启动一次 supervisor；会执行真实设备副作用")
    auto_run.add_argument("--serial", required=True, help="绑定的 Android 设备 serial")
    auto_run.add_argument("--max-actions", type=int, default=20, help="本次最多执行的 workflow 数（默认 20）")
    auto_run.add_argument("--max-idle-waits", type=int, default=4, help="连续空闲等待次数上限（默认 4）")
    auto_run.add_argument("--workflow-timeout-s", type=int, default=600, help="单个工作流总时间预算秒数（默认 600）")
    auto_run.add_argument("--unread-refresh-s", type=int, default=900, help="空闲未读刷新间隔秒数（默认 900）")
    auto_run.add_argument("--night-start", default="22:00", help="夜间开始 HH:MM（默认 22:00）")
    auto_run.add_argument("--night-end", default="08:00", help="夜间结束 HH:MM（默认 08:00）")
    auto_run.add_argument(
        "--dry-run", action="store_true",
        help="只读模式：只执行 cleanup --dry-run，不处理未读/新职位",
    )
    auto_run.set_defaults(subcommand="run", handler=auto_command)
    auto_parser.set_defaults(handler=auto_command)

    # workflow
    workflow_parser = subparsers.add_parser("workflow", help="工作流执行工具")
    workflow_parser.add_argument("workflow_id", help="工作流 ID；支持 new-jobs、unread-messages、unread-reply、chat-shortcut 和 cleanup")
    workflow_parser.add_argument("--serial", help="绑定的 Android 设备 serial（设备工作流必填）")
    workflow_parser.add_argument("--action", choices=["resume", "confirm-resume", "wechat", "confirm-wechat", "phone", "confirm-phone", "cancel"], help="chat-shortcut 顶部入口；confirm-* 确认对应入口预览，cancel 关闭预览")
    workflow_parser.add_argument("--expect-conversation", default=None, help="chat-shortcut cancel 关闭后核对的会话键")
    workflow_parser.add_argument("--db", default=None, help="未读工作流数据库路径（默认读取 .env 的 DB_PATH）")
    workflow_parser.add_argument("--profile", default=None, help="画像 JSON 路径（默认 llm/profile/profile.local.json；仅 new-jobs/unread-messages/unread-reply）")
    workflow_parser.add_argument(
        "--conversation",
        help="unread-reply 目标：精确 conversation_key 或 Inbox item_id",
    )
    workflow_parser.add_argument("--manual", action="store_true", help="人工已确认本次新职位批次，跳过冷却（日限仍生效）")
    workflow_parser.add_argument(
        "--max-conversations", nargs="?", const="", default=None,
        help="未读工作流本次最多打开的未读会话数（正整数）",
    )
    workflow_parser.add_argument(
        "--authorize-replies", action=argparse.BooleanOptionalAction, default=None,
        help=(
            "发送经策略核验的文本回复；未读工作流默认开启，"
            "用 --no-authorize-replies 关闭"
        ),
    )
    workflow_parser.add_argument(
        "--authorize-resume", action=argparse.BooleanOptionalAction, default=None,
        help="在非拒绝会话中发一次简历；未读工作流默认开启，用 --no-authorize-resume 关闭",
    )
    workflow_parser.add_argument(
        "--authorize-wechat", action=argparse.BooleanOptionalAction, default=None,
        help="在非拒绝会话中请求交换微信一次；未读工作流默认开启，用 --no-authorize-wechat 关闭",
    )
    workflow_parser.add_argument(
        "--authorize-phone", action=argparse.BooleanOptionalAction, default=None,
        help="在非拒绝会话中请求交换电话一次；未读工作流默认开启，用 --no-authorize-phone 关闭",
    )
    workflow_parser.add_argument(
        "--authorize-delete-rejected", action=argparse.BooleanOptionalAction, default=True,
        help=(
            "删除被模型判为明确拒绝的会话；默认开启，"
            "用 --no-authorize-delete-rejected 关闭（仅手机端）"
        ),
    )
    workflow_parser.add_argument("--max-seconds", type=int, default=600, help="本次工作流的总时间预算秒数（默认：600）")
    workflow_parser.add_argument(
        "--dry-run", action="store_true",
        help="仅扫描并输出候选摘要，不产生删除副作用（仅 cleanup）",
    )
    workflow_parser.add_argument(
        "--delete", action="store_true",
        help="cleanup 正式删除已读且严格超期的 HR 会话；与 --dry-run 互斥，需显式给出",
    )
    workflow_parser.add_argument(
        "--evidence-dir",
        help="可选：保存 open_job 同一次点击前后截图/XML、目标矩形和点击点；建议放在忽略的 data/acceptance 下",
    )
    workflow_parser.add_argument("--format", choices=["text", "json"], default="text", help="输出格式（默认：text）")
    workflow_parser.set_defaults(handler=workflow_command)

    return parser


# 兼容旧名
build_parser = _make_parser


def _positive_conversation_limit(value: object) -> int | None:
    """将单次 CLI 会话上限转换为正整数，非法值留给专用 JSON 错误处理。"""

    if value is None:
        return None
    if isinstance(value, str):
        try:
            value = int(value)
        except ValueError:
            return None
    if type(value) is int and value > 0:
        return value
    return None


_UNREAD_AUTHORIZATION_FLAGS = (
    "authorize_replies",
    "authorize_resume",
    "authorize_wechat",
    "authorize_phone",
)


def _resolve_authorization_defaults(args: argparse.Namespace) -> None:
    """未读工作流默认执行全部动作；只有显式 ``--no-*`` 才关闭。

    解析器把这四个开关的缺省留空，以便清理等工作流仍能识别“显式传入的授权选项”
    并拒绝。这里只对 unread-messages 与 unread-reply 把缺省补成 True；用户显式
    给出的 True/False 保持不变。
    """

    if getattr(args, "command", None) != "workflow":
        return
    if getattr(args, "workflow_id", None) not in {"unread-messages", "unread-reply"}:
        return
    for attribute in _UNREAD_AUTHORIZATION_FLAGS:
        if getattr(args, attribute, None) is None:
            setattr(args, attribute, True)


def _capture_authorization_sources(args: argparse.Namespace, argv: Sequence[str]) -> None:
    """记录授权开关的显式来源；默认值和显式关闭都不伪装成用户授权。"""

    flags = {
        "authorize_replies": "replies",
        "authorize_resume": "resume",
        "authorize_wechat": "wechat",
        "authorize_phone": "phone",
        "authorize_delete_rejected": "delete_rejected",
    }
    sources = {}
    for flag, key in flags.items():
        enabled_flag = f"--{flag.replace('_', '-')}"
        disabled_flag = f"--no-{flag.replace('_', '-')}"
        explicit = enabled_flag in argv or disabled_flag in argv
        enabled = getattr(args, flag, None)
        if explicit:
            sources[key] = "user_explicit" if enabled is True else "none"
        else:
            sources[key] = "policy_default" if enabled is True else "none"
    if getattr(args, "workflow_id", None) == "new-jobs":
        sources["job_send"] = "policy_default"
    if getattr(args, "command", None) == "inbox" and getattr(args, "subcommand", None) in {"reply", "dismiss"}:
        sources["inbox_reply"] = "user_explicit"
    args.authorization_sources = sources


def main(argv: Sequence[str] | None = None) -> int:
    """解析命令行参数，执行选定命令并返回其退出码。"""

    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, OSError, ValueError):
            pass

    try:
        arguments = list(sys.argv[1:] if argv is None else argv)
        parser = _make_parser()
        if not arguments:
            parser.print_help()
            return 0
        if any(argument in {"-h", "--help"} for argument in arguments):
            parser.parse_args(arguments)
        args = parser.parse_args(arguments)
        _capture_authorization_sources(args, arguments)
        if args.command == "workflow" and getattr(args, "workflow_id", None) == "cleanup":
            from .commands.cleanup import (
                cleanup_argument_error,
                cleanup_command as run_cleanup,
                cleanup_failure,
                new_cleanup_operation_id,
            )

            operation_id = new_cleanup_operation_id()
            dry_run = bool(getattr(args, "dry_run", False))
            reason = cleanup_argument_error(args)
            if reason is not None:
                return emit_json(cleanup_failure(operation_id, reason, dry_run=dry_run), 2)
            try:
                settings = load_settings()
            except ConfigError:
                return emit_json(
                    cleanup_failure(operation_id, "settings_invalid", dry_run=dry_run), 2,
                )
            args.settings = settings
            args.operation_id = operation_id
            from .commands.workflow import dispatch_logged as _dispatch
            return _dispatch("message_cleanup", lambda: run_cleanup(args), args)
        if args.command == "workflow" and getattr(args, "dry_run", False) is True:
            return emit_json({
                "workflow": getattr(args, "workflow_id", None) or "unknown",
                "status": "failed",
                "reason": "dry_run_unsupported",
                "errors": ["dry_run_unsupported"],
            }, 2)
        if args.command == "workflow" and getattr(args, "delete", False) is True:
            return emit_json({
                "workflow": getattr(args, "workflow_id", None) or "unknown",
                "status": "failed",
                "reason": "delete_unsupported",
                "errors": ["delete_unsupported"],
            }, 2)
        if (
            args.command == "workflow"
            and (
                getattr(args, "db", None) is not None
                or getattr(args, "max_conversations", None) is not None
            )
            and getattr(args, "workflow_id", None) not in {"unread-messages", "unread-reply"}
        ):
            return workflow_command(args)
        if args.command == "workflow" and getattr(args, "workflow_id", None) == "unread-messages":
            raw_limit = getattr(args, "max_conversations", None)
            parsed_limit = _positive_conversation_limit(raw_limit)
            if raw_limit is not None and parsed_limit is None:
                payload = {
                    "workflow": "unread_messages",
                    "operation_id": None,
                    "status": "failed",
                    "reason": "max_conversations_invalid",
                    "preflight_errors": [],
                    "counts": {},
                    "unread_remaining": None,
                    "unresolved_pending": 0,
                    "final_page": "unknown",
                }
                if raw_limit is not None:
                    payload.update({
                        "execution_mode": "decision",
                        "conversation_limit": parsed_limit,
                        "capture_count": 0,
                    })
                return emit_json(payload, 2)
            args.max_conversations = parsed_limit
        if args.command == "doctor" and args.subcommand in {"check", "fix"}:
            json_output = bool(getattr(args, "json_output", False)) or getattr(args, "format", "text") == "json"
            return run_doctor(
                args.subcommand, json_output=json_output, workflow=args.workflow,
                probe_llm=args.probe_llm, profile_path=getattr(args, "profile", None),
            )

        if args.command == "inbox":
            from .commands.inbox import inbox_failure

            device_command = args.subcommand in {"verify", "reply", "reconcile", "reconcile-reply"}
            workflow_name = "inbox_" + args.subcommand.replace("-", "_")
            if device_command:
                from .commands.workflow import _new_operation_id, dispatch_logged

                args.operation_id = _new_operation_id(workflow_name)
            try:
                args.settings = load_settings()
            except ConfigError:
                return emit_json(inbox_failure(
                    args.subcommand, "settings_invalid", operation_id=getattr(args, "operation_id", None),
                ), 2)
            if device_command:
                return dispatch_logged(workflow_name, lambda: inbox_command(args), args)
            return inbox_command(args)

        try:
            settings = load_settings()
        except ConfigError:
            if args.command == "workflow" and getattr(args, "workflow_id", None) == "unread-messages":
                payload = {
                    "workflow": "unread_messages",
                    "operation_id": None,
                    "status": "failed",
                    "reason": "settings_invalid",
                    "preflight_errors": [],
                    "counts": {},
                    "unread_remaining": None,
                    "unresolved_pending": 0,
                    "final_page": "unknown",
                }
                if getattr(args, "max_conversations", None) is not None:
                    payload.update({
                        "execution_mode": "decision",
                        "conversation_limit": _positive_conversation_limit(
                            getattr(args, "max_conversations", None)
                        ),
                        "capture_count": 0,
                    })
                return emit_json(payload, 2)
            if args.command == "workflow" and getattr(args, "workflow_id", None) == "unread-reply":
                from .commands.unread_reply import _failed, new_operation_id

                return emit_json(_failed(new_operation_id(), "settings_invalid"), 2)
            raise
        parser = _make_parser(settings)
        args = parser.parse_args(arguments)
        args.settings = settings
        _resolve_authorization_defaults(args)
        _capture_authorization_sources(args, arguments)

        if args.command == "doctor":
            return doctor_command(args)

        handler = getattr(args, "handler", None)
        if handler is None:
            parser.print_help()
            return 0
        return handler(args)
    except KeyboardInterrupt:
        print("\nInterrupted by user", file=sys.stderr)
        return 130
    except ConfigError as error:
        print(f"Config error: {error}", file=sys.stderr)
        return 2
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
