"""用纯合成帧预演未读图的 target 回复与批量筛选、扫描和回复路径。"""

from __future__ import annotations

import json
import socket
import subprocess
import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import patch

from actions.boss.actions import BossActions
from actions.device.trace import TraceContext
from actions.device.interface import DeviceOperationError
from database import (
    HRConversation, OperationRecord, WorkflowDecision, insert_model,
    transaction,
)
from llm.schemas import Profile, ProfileIdentity, ProfileSource
from tests.replay.device import ReplayDevice
from tests.replay.sequence import load_sequence
from tests.replay.sequence_fixtures import (
    synthetic_generic_overlay_fields_xml, synthetic_sequence,
)
from tests.support.clock import ClockTestCase
from tests.support.database import initialized_db
from workflows.boss.hr_decision import Evidence, HrDecision, HrDecisionResult
from workflows.boss.unread import graph as unread_graph
from workflows.boss.unread import nodes_actions as unread_nodes_actions
from workflows.context import RunContext


CONVERSATION_KEY = "boss:contact:synthetic-recruiter"
CONTACT = "合成招聘者"
COMPANY = "虚构样例公司"
INBOUND = "想了解一下这个岗位的经历。"
REPLY = "我有相关的合成项目经历，可以进一步介绍。"
PACKAGE = "com.hpbr.bosszhipin"


def _message(message_id: str, direction: str, content: str) -> str:
    """生成带显式方向、消息键和正文的合成聊天气泡。"""
    return (
        f'<node resource-id="synthetic:id/message_item" direction="{direction}" '
        f'message-id="{message_id}"><node resource-id="synthetic:id/tv_content_text" '
        f'text="{content}" bounds="[30,100][270,150]" /></node>'
    )


def _chat_xml(
    *, include_reply: bool = False, draft: bool = False,
    contact: str = CONTACT, company: str = COMPANY, inbound: str = INBOUND,
    reply: str = REPLY, generic_fields: bool = False,
) -> str:
    """生成可由 BOSS 页面、聊天和发送解析器读取的最小聊天 XML。"""
    messages = _message("synthetic-hr-1", "inbound", inbound)
    if include_reply:
        messages += _message("synthetic-out-1", "outbound", reply)
    input_text = reply if draft else ""
    xml = (
        '<hierarchy at-bottom="true" at-top="true">'
        f'<node resource-id="synthetic:id/chat_header_contact" text="{contact}" />'
        f'<node resource-id="synthetic:id/chat_header_company" text="{company}" />'
        f'<node resource-id="synthetic:id/mRecycleView" at-bottom="true">{messages}</node>'
        f'<node class="android.widget.EditText" resource-id="synthetic:id/edit_text" '
        f'text="{input_text}" bounds="[10,220][180,270]" />'
        '<node resource-id="synthetic:id/btn_send" text="发送" clickable="true" '
        'bounds="[210,220][290,270]" />'
        '</hierarchy>'
    )
    if generic_fields:
        xml = xml.replace(
            "</hierarchy>",
            synthetic_generic_overlay_fields_xml(width=300, height=300) + "</hierarchy>",
        )
    return xml


def _top_chat_xml(*, requested: tuple[str, ...] = ()) -> str:
    """生成带三项唯一、精确顶部入口标签的合成聊天页。"""
    labels = {"phone": "换电话", "wechat": "换微信", "resume": "发简历"}
    labels.update({key: "请求中" for key in requested})
    positions = {
        "phone": (20, 40, 80, 70), "wechat": (110, 40, 180, 70),
        "resume": (210, 40, 280, 70),
    }
    toolbar = "<node resource-id=\"synthetic:id/mTempExchangeLayout\">"
    for key in ("phone", "wechat", "resume"):
        left, top, right, bottom = positions[key]
        toolbar += (
            f'<node clickable="true" bounds="[{left},{top}][{right},{bottom}]">'
            f'<node resource-id="synthetic:id/mTextView" text="{labels[key]}" '
            f'bounds="[{left},{top}][{right},{bottom}]" /></node>'
        )
    return _chat_xml().replace("</hierarchy>", f"{toolbar}</node></hierarchy>")


def _top_dialog_xml(kind: str) -> str:
    """生成对应简历或交换动作的可确认合成弹窗。"""
    if kind == "resume":
        heading = '<node resource-id="synthetic:id/mTitleView" text="确定发送附件简历吗" />'
        controls = '<node resource-id="synthetic:id/ll_buttons" />'
        confirm = "确定"
    else:
        title = "确认交换微信吗" if kind == "wechat" else "确认交换电话吗"
        heading = (
            f'<node resource-id="synthetic:id/mTitleView" text="{title}" />'
            '<node resource-id="synthetic:id/mExchangeText" text="合成交换信息" />'
        )
        controls = '<node clickable="true" text="取消" bounds="[20,210][100,250]" />'
        confirm = "确认"
    return (
        '<hierarchy><node class="android.app.Dialog" resource-id="synthetic:id/dialog">'
        f'{heading}{controls}'
        f'<node clickable="true" text="{confirm}" bounds="[110,210][190,250]" />'
        '</node></hierarchy>'
    )


def _delete_menu_xml() -> str:
    """生成锚定目标行的合成长按菜单，供真实 B4 解析器定位。"""
    base = _list_xml()
    menu = (
        '<node resource-id="synthetic:id/popup_surface" bounds="[90,160][210,260]">'
        '<node clickable="true" text="置顶消息" bounds="[100,170][200,205]" />'
        '<node clickable="true" text="删除消息" bounds="[100,210][200,245]" />'
        '</node>'
    )
    return base.replace("</hierarchy>", f"{menu}</hierarchy>")


def _delete_confirmation_xml() -> str:
    """生成包含目标联系人和唯一删除按钮的标准确认弹窗。"""
    return (
        '<hierarchy><node class="android.app.Dialog" resource-id="synthetic:id/dialog">'
        '<node text="温馨提示" /><node text="确认删除与合成招聘者的聊天吗？" />'
        '<node clickable="true" text="取消" bounds="[20,250][100,290]" />'
        '<node clickable="true" text="删除" bounds="[180,250][280,290]" />'
        '</node></hierarchy>'
    )


def _list_xml(
    *, active: bool = False, panel: bool = False, selected: bool = False,
    with_target: bool = True, duplicate_target: bool = False,
    no_target_bounds: bool = False, same_name_second_company: bool = False,
) -> str:
    """生成已读、目标未读、后续未读三行及可确认的消息筛选覆盖层。"""
    rows = ""
    second_company = "另一家虚构公司" if same_name_second_company else COMPANY
    items = (
        ("合成已读招聘者", False, "虚构已读公司"),
        (CONTACT, True, COMPANY),
        ("合成后续招聘者", True, "虚构后续公司"),
    )
    if same_name_second_company:
        items = (
            ("合成已读招聘者", False, "虚构已读公司"),
            (CONTACT, True, COMPANY),
            (CONTACT, True, second_company),
        )
    if duplicate_target:
        items = (items[0], (CONTACT, True, COMPANY), (CONTACT, True, COMPANY), items[2])
    if not with_target:
        items = (items[0], items[2])
    if active:
        # 激活筛选后的列表不再保留明确已读行；首行仍落在可点击中宫区域。
        items = tuple(item for item in items if item[1])
        base_top = 160
    else:
        base_top = 50
    for index, (contact, unread, company) in enumerate(items):
        top = base_top + index * 110
        bounds = "" if no_target_bounds and contact == CONTACT else f' bounds="[10,{top}][290,{top + 100}]"'
        rows += (
            f'<node resource-id="synthetic:id/conversation_row" kind="hr" '
            f'unread="{str(unread).lower()}" clickable="true" '
            f'{bounds}>'
            f'<node resource-id="synthetic:id/tv_name" text="{contact}" />'
            f'<node resource-id="synthetic:id/company" text="{company}" />'
            f'<node resource-id="synthetic:id/tv_msg" text="{INBOUND}" />'
            '<node resource-id="synthetic:id/tv_time_v2" text="12:00" />'
            '</node>'
        )
    overlay = (
        '<node resource-id="synthetic:id/ll_filter_container">'
        f'<node resource-id="synthetic:id/ll_options" selected="{str(selected).lower()}" '
        'bounds="[10,160][90,210]">'
        '<node resource-id="synthetic:id/tv_option_name" text="未读" /></node>'
        '<node resource-id="synthetic:id/btn_confirm" text="确定" '
        'bounds="[210,220][290,270]" /></node>'
    ) if panel else ""
    return (
        '<hierarchy bounds="[0,0][300,450]">'
        f'<node resource-id="synthetic:id/tv_filter" text="{"取消筛选" if active else "筛选"}" '
        'bounds="[210,10][290,40]" />'
        '<node resource-id="synthetic:id/recyclerview" '
        'class="androidx.recyclerview.widget.RecyclerView" bounds="[0,45][300,400]">'
        f'{rows}</node>{overlay}</hierarchy>'
    )


class _AuditReplayDevice(ReplayDevice):
    """在虚拟发送点击前验证持久化授权与 inflight 顺序。"""

    def __init__(
        self, *args, connection, operation_id: str,
        report_send_unknown: bool = False, report_top_unknown: bool = False, **kwargs,
    ) -> None:
        """绑定临时数据库，供发送点击边界检查审计状态。"""
        super().__init__(*args, **kwargs)
        self.connection = connection
        self.operation_id = operation_id
        self.report_send_unknown = report_send_unknown
        self.report_top_unknown = report_top_unknown
        self.send_click_audit: list[tuple[int, int]] = []
        self.write_attempts: list[tuple[str, str, str | None]] = []

    def tap(self, x: int, y: int, **kwargs) -> None:
        """在 bottom_right 发送点击前核实决定、输入与发送 inflight 已落库。"""
        is_send = self.frame["foreground"]["activity"].endswith("ChatRoomActivity") \
            and x >= 200 and y >= 200
        size = self.frame.get("screen_size", {"width": 300, "height": 300})
        row = ("top", "middle", "bottom")[y * 3 // size["height"]]
        column = ("left", "center", "right")[x * 3 // size["width"]]
        self.write_attempts.append(("tap", f"{row}_{column}", None))
        if is_send:
            rows = self.connection.execute(
                """SELECT id, decision_type, action_result, decision_value
                   FROM workflow_decisions WHERE operation_id = ? ORDER BY id""",
                (self.operation_id,),
            ).fetchall()
            decisions = [row for row in rows if row["decision_type"] == "hr_decision"]
            actions = [
                row for row in rows if row["decision_type"] == "graph_action"
            ]
            self.send_click_audit.append((len(decisions), len(actions)))
            self._send_click_rows = rows
        super().tap(x, y, **kwargs)
        if self.report_top_unknown and self.frame["foreground"]["activity"].endswith("ChatRoomActivity") \
                and y < 100 and x >= 200:
            self.report_top_unknown = False
            raise DeviceOperationError(
                operation="tap", reason="synthetic_top_result_unknown",
                effect_may_have_occurred=True,
            )
        if is_send and self.report_send_unknown:
            raise DeviceOperationError(
                operation="tap", reason="synthetic_result_unknown",
                effect_may_have_occurred=True,
            )


class UnreadGraphReplayTests(ClockTestCase):
    """覆盖单会话与批量模式的授权门、筛选恢复及有限虚拟回复动作。"""

    def _run(
        self, *, authorize_replies: bool, report_send_unknown: bool = False,
        batch: bool = False, initial_filter: bool = False,
        batch_conversations: int = 1,
        top_actions: bool = False, authorize_top_actions: bool = False,
        decision_intent: str = "interested", authorize_delete_rejected: bool = False,
        duplicate_target: bool = False, delete_keeps_target: bool = False,
        delete_not_performed: bool = False, rerun: bool = False,
        report_top_unknown: bool = False, settled_top_actions: bool = False,
        generic_fields: bool = False,
    ) -> tuple[dict, object, list[int], object]:
        """在隔离临时目录执行一轮未读图，并返回结果与离线证据。"""
        if batch_conversations not in {1, 2}:
            raise ValueError("synthetic batch fixture supports one or two conversations")
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)

        def chat_xml(**kwargs: object) -> str:
            """按本轮场景统一附加普通聊天通用字段或保持最小聊天 XML。"""
            return _chat_xml(**kwargs, generic_fields=generic_fields)
        steps = []
        two_session_list = batch and batch_conversations == 2
        if batch and not initial_filter:
            steps.extend([
                ("tap", "top_right", None, _list_xml(
                    panel=True, same_name_second_company=two_session_list,
                )),
                ("tap", "middle_left", None, _list_xml(
                    panel=True, selected=True, same_name_second_company=two_session_list,
                )),
                ("tap", "middle_right", None, _list_xml(
                    active=True, same_name_second_company=two_session_list,
                )),
            ])
        if batch:
            steps.append(("tap", "middle_center", None, chat_xml()))
        if top_actions:
            steps.append(("tap", "top_right", None, _top_dialog_xml("resume")))
            if not report_top_unknown:
                steps.extend([
                    ("tap", "bottom_center", None, _top_chat_xml(requested=("resume",))),
                    ("tap", "top_center", None, _top_dialog_xml("wechat")),
                    ("tap", "bottom_center", None, _top_chat_xml(requested=("resume", "wechat"))),
                    ("tap", "top_left", None, _top_dialog_xml("phone")),
                    ("tap", "bottom_center", None, _top_chat_xml(requested=("resume", "wechat", "phone"))),
                ])
        if decision_intent == "rejected":
            steps.append(("press_key", "system", "BACK", _list_xml(
                duplicate_target=duplicate_target, no_target_bounds=delete_not_performed,
            )))
            if not delete_not_performed:
                steps.extend([
                    ("long_press", "middle_center", None, _delete_menu_xml()),
                    ("tap", "middle_center", None, _delete_confirmation_xml()),
                    ("tap", "bottom_right", None, _list_xml(
                        with_target=delete_keeps_target, duplicate_target=duplicate_target,
                    )),
                ])
            if rerun and delete_keeps_target:
                # 未知删除后的恢复只允许按当前列表定位目标会话；不再次长按或确认删除。
                steps.append(("tap", "middle_center", None, chat_xml()))
        if authorize_replies or not batch:
            conversations_to_reply = batch_conversations if batch else 1
            for conversation_index in range(conversations_to_reply):
                is_second = conversation_index == 1
                company = "另一家虚构公司" if is_second else COMPANY
                inbound = "另一条合成入站消息，只属于第二家公司。" if is_second else INBOUND
                reply = "第二家公司对应的独立合成回复。" if is_second else REPLY
                chat = chat_xml(contact=CONTACT, company=company, inbound=inbound, reply=reply)
                steps.extend([
                    ("prepare_text_input", "keyboard", None, chat),
                    ("tap", "bottom_left", None, chat),
                    ("input_text", "keyboard", "append", chat_xml(
                        draft=True, contact=CONTACT, company=company, inbound=inbound, reply=reply,
                    )),
                    ("tap", "bottom_right", None, chat_xml(
                        include_reply=True, contact=CONTACT, company=company,
                        inbound=inbound, reply=reply,
                    )),
                    ("restore_text_input", "keyboard", None, chat_xml(
                        include_reply=True, contact=CONTACT, company=company,
                        inbound=inbound, reply=reply,
                    )),
                ])
                if batch and not is_second and batch_conversations == 2:
                    steps.extend([
                        ("press_key", "system", "BACK", _list_xml(
                            active=True, same_name_second_company=True,
                        )),
                        ("tap", "bottom_center", None, chat_xml(
                            contact=CONTACT, company="另一家虚构公司",
                            inbound="另一条合成入站消息，只属于第二家公司。",
                            reply="第二家公司对应的独立合成回复。",
                        )),
                    ])
        if batch:
            steps.append(("press_key", "system", "BACK", _list_xml(
                active=True, same_name_second_company=two_session_list,
            )))
            if not initial_filter:
                steps.append(("tap", "top_right", None, _list_xml(
                    same_name_second_company=two_session_list,
                )))
        frame_rows, sequence_data = synthetic_sequence(root, frame_count=max(9, len(steps) + 1))
        frame_rows = frame_rows[:len(steps) + 1]
        frame_ids = [row["frame_id"] for row in frame_rows]
        sequence_data = {
            "version": sequence_data["version"],
            "frame_ids": frame_ids,
            "transitions": [
                {
                    "from_frame": frame_ids[index],
                    "to_frame": frame_ids[index + 1],
                    "signature": {
                        "operation": operation,
                        "target": target,
                        "parameter": parameter,
                    },
                }
                for index, (operation, target, parameter, _xml) in enumerate(steps)
            ],
        }
        xml_by_frame = [
            _list_xml(active=initial_filter, same_name_second_company=two_session_list) if batch else (
                _top_chat_xml() if top_actions else chat_xml()
            ),
            *(step[3] for step in steps),
        ]
        for row, xml in zip(frame_rows, xml_by_frame):
            (root / row["files"]["xml"]).write_text(xml, encoding="utf-8")
            row["foreground"] = {
                "package": PACKAGE,
                "activity": "synthetic.ChatRoomActivity" if (
                    "EditText" in xml or "android.app.Dialog" in xml
                    or "mTempExchangeLayout" in xml
                ) else "synthetic.MessageActivity",
            }
            row["screen_size"] = {
                "width": 300,
                "height": 300 if ("EditText" in xml or "android.app.Dialog" in xml) else 450,
            }
        sequence_path = root / "sequence.json"
        sequence_path.write_text(json.dumps(sequence_data), encoding="utf-8")
        sequence = load_sequence(sequence_path, frame_rows)

        database_path = root / "business.sqlite3"
        connection = initialized_db(database_path)
        self.addCleanup(connection.close)
        with transaction(connection):
            insert_model(connection, HRConversation(
                conversation_key=CONVERSATION_KEY,
                platform="boss",
                contact_name=CONTACT,
                company=COMPANY,
                position="合成职位",
            ))
            if settled_top_actions:
                # 预置同一会话五种顶部动作均为 performed 的业务记录，跨 operation 可读；
                # 该 seed operation 已关闭，不会抢占本轮图的根 operation。
                insert_model(connection, OperationRecord(
                    operation_id="synthetic-unread-graph-seed",
                    platform="boss",
                    workflow_id=unread_graph.UNREAD_GRAPH_WORKFLOW_ID,
                    started_at="2026-12-14T00:00:00+08:00",
                    ended_at="2026-12-14T00:00:01+08:00",
                    final_status="completed",
                    final_reason="synthetic_settled_seed",
                ))
                for action_type in (
                    "unread_resume", "unread_wechat_entry", "unread_wechat_confirm",
                    "unread_phone_entry", "unread_phone_confirm",
                ):
                    insert_model(connection, WorkflowDecision(
                        operation_id="synthetic-unread-graph-seed",
                        workflow_id=unread_graph.UNREAD_GRAPH_WORKFLOW_ID,
                        decision_type="graph_action",
                        subject_type="conversation",
                        subject_key=CONVERSATION_KEY,
                        decision_value=json.dumps({
                            "version": 1, "state": "performed",
                            "action_type": action_type,
                            "subject_type": "conversation",
                            "subject_key": CONVERSATION_KEY,
                            "transitions": [],
                        }),
                        authorized=False,
                        authorization_source="none",
                        authorization_note="synthetic-settled",
                        action_taken=True,
                        action_result="performed",
                        created_at="2026-12-14T00:00:00+08:00",
                        updated_at="2026-12-14T00:00:00+08:00",
                    ))

        operation_id = "synthetic-unread-graph"
        trace = TraceContext.create(operation_id, log_dir=root / "logs")
        device = _AuditReplayDevice(
            frame_rows[0], root, trace=trace,
            allow_virtual_transitions=True, sequence=sequence,
            connection=connection, operation_id=operation_id,
            report_send_unknown=report_send_unknown,
            report_top_unknown=report_top_unknown,
        )
        actions = BossActions(device, boss_package=PACKAGE)
        delete_calls: list[int] = []
        delete_conversation = actions.delete_conversation

        def counted_delete(*args, **kwargs):
            """记录图向 B4 facade 的派发次数，同时保留真实删除动作。"""
            delete_calls.append(1)
            return delete_conversation(*args, **kwargs)

        actions.delete_conversation = counted_delete
        device.delete_calls = delete_calls
        send_text_calls: list[int] = []
        send_text = actions.send_text

        def counted_send_text(*args, **kwargs):
            """记录动作 facade 调用次数，同时运行原始发送核验实现。"""
            send_text_calls.append(1)
            return send_text(*args, **kwargs)

        actions.send_text = counted_send_text
        action_results = {"filter": [], "restore": [], "open": [], "read": []}
        for name, key in (
            ("set_conversation_filter", "filter"),
            ("restore_conversation_filter", "restore"), ("open_conversation", "open"),
            ("read_conversation_list", "read"),
        ):
            original = getattr(actions, name)

            def observed_action(*args, _original=original, _key=key, **kwargs):
                """保留真实动作执行，记录输入对象与解析结果供批量断言。"""
                value = _original(*args, **kwargs)
                action_results[_key].append((args, value))
                return value

            setattr(actions, name, observed_action)
        device.action_results = action_results
        settings = unread_graph.Settings(
            db_path=str(database_path),
            trace_log_dir=str(root / "logs"),
            adb_path="synthetic-unused-adb",
            visual_review_mode="fallback",
        )
        profile = Profile(
            schema_version=1,
            source=ProfileSource(kind="fact_list_markdown", revision=0),
            identity=ProfileIdentity(
                disclosure="我在协助候选人沟通。",
                first_reply_order="answer_then_disclose",
            ),
            keeps_contact=False,
            facts=[],
        )
        run_context = RunContext(
            connection=connection,
            operation_id=operation_id,
            max_seconds=120,
            authorization_sources={"replies": "user_explicit"},
        )
        adapter_calls: list[int] = []

        def decision_adapter(view, _profile, _settings, *, target_message_key, **kwargs):
            """返回带真实入站引用的固定合成草稿决定。"""
            adapter_calls.append(len(view.messages))
            second_inbound = "另一条合成入站消息，只属于第二家公司。"
            is_second = (
                batch and batch_conversations == 2 and len(adapter_calls) == 2
            )
            target_quote = second_inbound if is_second else INBOUND
            response = "第二家公司对应的独立合成回复。" if is_second else REPLY
            return HrDecisionResult(decision=HrDecision(
                intent=decision_intent,
                response_mode="draft",
                evidence=(Evidence(target_message_key, target_quote),),
                sub_intents=(),
                reply_text=response,
                human_reason="",
                human_reason_codes=(),
                used_fact_keys=(),
                missing_fact_keys=(),
                target_message_key=target_message_key,
                profile_revision=0,
                prompt_version="synthetic-replay-v1",
                prompt_sha256="synthetic",
            ))

        def deny_network(*_args, **_kwargs):
            """若合成路径意外走到外部网络，立即让测试失败。"""
            raise AssertionError("synthetic replay attempted network transport")

        review_guard = (
            patch.object(
                unread_nodes_actions, "run_top_entry_review",
                side_effect=AssertionError("settled must not call top review"),
            )
            if settled_top_actions else nullcontext()
        )
        with review_guard, \
                patch.object(subprocess, "Popen", side_effect=AssertionError("subprocess forbidden")) as popen, \
                patch.object(subprocess, "run", side_effect=AssertionError("subprocess forbidden")) as run, \
                patch.object(socket, "socket", side_effect=AssertionError("network forbidden")) as network:
            result = unread_graph.run_unread_graph(
                connection,
                ctx=run_context,
                actions=actions,
                settings=settings,
                profile=profile,
                business_db_path=database_path,
                authorize_replies=authorize_replies,
                authorize_resume=authorize_top_actions,
                authorize_wechat=authorize_top_actions,
                authorize_phone=authorize_top_actions,
                authorize_delete_rejected=authorize_delete_rejected,
                keyboard_package="synthetic.keyboard",
                transport=deny_network,
                decision_adapter=decision_adapter,
                holding_adapter=lambda *_args, **_kwargs: None,
                **(
                    {"max_conversations": batch_conversations}
                    if batch else {"target_conversation": CONVERSATION_KEY}
                ),
                recovery_dir=root / "recovery",
                max_seconds=120,
            )
            if rerun:
                rerun_context = RunContext(
                    connection=connection,
                    operation_id=f"{operation_id}-rerun",
                    max_seconds=120,
                    authorization_sources={"replies": "user_explicit"},
                )
                result = unread_graph.run_unread_graph(
                    connection,
                    ctx=rerun_context,
                    actions=actions,
                    settings=settings,
                    profile=profile,
                    business_db_path=database_path,
                    authorize_replies=authorize_replies,
                    authorize_resume=authorize_top_actions,
                    authorize_wechat=authorize_top_actions,
                    authorize_phone=authorize_top_actions,
                    authorize_delete_rejected=authorize_delete_rejected,
                    keyboard_package="synthetic.keyboard",
                    transport=deny_network,
                    decision_adapter=decision_adapter,
                    holding_adapter=lambda *_args, **_kwargs: None,
                    **(
                        {"max_conversations": batch_conversations}
                        if batch else {"target_conversation": CONVERSATION_KEY}
                    ),
                    recovery_dir=root / "recovery",
                    max_seconds=120,
                )
        popen.assert_not_called()
        run.assert_not_called()
        network.assert_not_called()
        return result, device, adapter_calls, (connection, send_text_calls)

    def _assert_temp_storage(self, result: dict, device: ReplayDevice, connection) -> None:
        """确认业务数据库与 LangGraph checkpoint 都限定在本用例临时目录。"""
        database_path = next(
            row["file"] for row in connection.execute("PRAGMA database_list")
            if row["name"] == "main"
        )
        self.assertEqual(
            Path(database_path).resolve(),
            (device.corpus_root / "business.sqlite3").resolve(),
        )
        checkpoint_path = Path(result["checkpoint_path"]).resolve()
        self.assertTrue(checkpoint_path.is_relative_to(device.corpus_root.resolve()))

    def test_unauthorized_target_records_decision_without_send_click(self) -> None:
        """未授权目标模式记录决定并审计，但不点击、输入或应用筛选。"""
        result, device, adapter_calls, evidence = self._run(authorize_replies=False)
        connection, send_text_calls = evidence
        self._assert_temp_storage(result, device, connection)
        self.assertEqual(adapter_calls, [1])
        self.assertEqual(result["conversation_key"], CONVERSATION_KEY)
        self.assertEqual(
            [call["signature"]["operation"] for call in device.virtual_calls], [],
        )
        self.assertFalse(any(call in {"tap", "input_text", "prepare_text_input"}
                             for call in device.calls))
        self.assertFalse(any("filter" in call or "scan" in call for call in device.calls))
        self.assertEqual(send_text_calls, [])
        rows = connection.execute(
            "SELECT decision_type, authorized FROM workflow_decisions WHERE operation_id = ?",
            ("synthetic-unread-graph",),
        ).fetchall()
        hr_decisions = [row for row in rows if row["decision_type"] == "hr_decision"]
        self.assertEqual(len(hr_decisions), 1)
        self.assertFalse(bool(hr_decisions[0]["authorized"]))
        self.assertFalse(any(row["decision_type"] in {"hr_reply", "graph_action"}
                             for row in rows))

    def test_authorized_target_sends_once_after_decision_and_reservation(self) -> None:
        """授权路径先持久化决定与动作门，再单次输入和虚拟发送核验。"""
        result, device, adapter_calls, evidence = self._run(authorize_replies=True)
        connection, send_text_calls = evidence
        self._assert_temp_storage(result, device, connection)
        self.assertEqual(adapter_calls, [1])
        self.assertEqual(result["conversation_key"], CONVERSATION_KEY)
        self.assertEqual(result["status"], "completed")
        writes = [call["signature"] for call in device.virtual_calls]
        self.assertEqual(
            [(row["operation"], row["target"], row["parameter"]) for row in writes],
            [
                ("prepare_text_input", "keyboard", None),
                ("tap", "bottom_left", None),
                ("input_text", "keyboard", "append"),
                ("tap", "bottom_right", None),
                ("restore_text_input", "keyboard", None),
            ],
        )
        self.assertEqual(device.calls.count("input_text"), 1)
        self.assertEqual(len(send_text_calls), 1)
        self.assertEqual(device.calls.count("tap"), 2, device.virtual_calls)
        self.assertFalse(any("filter" in call or "scan" in call for call in device.calls))
        self.assertEqual(device.send_click_audit, [(1, 2)])
        click_rows = device._send_click_rows
        decision_rows = [row for row in click_rows if row["decision_type"] == "hr_decision"]
        reply_rows = [row for row in click_rows if row["decision_type"] == "hr_reply"]
        graph_rows = [row for row in click_rows if row["decision_type"] == "graph_action"]
        self.assertEqual(len(decision_rows), 1)
        self.assertEqual(len(reply_rows), 1)
        self.assertEqual(len(graph_rows), 2)
        self.assertLess(decision_rows[0]["id"], reply_rows[0]["id"])
        self.assertLess(reply_rows[0]["id"], graph_rows[0]["id"])
        self.assertEqual(json.loads(reply_rows[0]["decision_value"])["state"], "inflight")
        graph_payloads = [json.loads(row["decision_value"]) for row in graph_rows]
        self.assertEqual(
            [(payload["action_type"], payload.get("inflight", False))
             for payload in graph_payloads],
            [("unread_reply_input", False), ("unread_reply_send", True)],
        )
        send_payload = next(
            payload for payload in graph_payloads
            if payload["action_type"] == "unread_reply_send"
        )
        self.assertEqual(send_payload["transitions"][-1]["to"], "inflight")
        self.assertEqual(connection.execute(
            "SELECT COUNT(*) FROM hr_messages WHERE direction = 'outbound'",
        ).fetchone()[0], 1)
        self.assertEqual(connection.execute(
            "SELECT content FROM hr_messages WHERE direction = 'outbound'",
        ).fetchone()[0], REPLY)

    def test_unknown_send_is_not_replayed(self) -> None:
        """发送点击已推进合成帧但设备回报 unknown 时，不再次输入或点击。"""
        result, device, _adapter_calls, evidence = self._run(
            authorize_replies=True, report_send_unknown=True,
        )
        connection, send_text_calls = evidence
        self._assert_temp_storage(result, device, connection)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(device.calls.count("input_text"), 1)
        self.assertEqual(len(send_text_calls), 1)
        self.assertEqual(device.calls.count("tap"), 2, device.virtual_calls)
        send_clicks = [
            call for call in device.virtual_calls
            if call["signature"]["operation"] == "tap"
            and call["signature"]["target"] == "bottom_right"
        ]
        self.assertEqual(len(send_clicks), 1)
        send_row = connection.execute(
            """SELECT action_result, decision_value FROM workflow_decisions
               WHERE decision_type = 'hr_reply' ORDER BY id DESC LIMIT 1""",
        ).fetchone()
        self.assertEqual(send_row["action_result"], "unknown")
        self.assertEqual(json.loads(send_row["decision_value"])["state"], "unknown")
        outbound = connection.execute(
            "SELECT COUNT(*) FROM hr_messages WHERE direction = 'outbound'",
        ).fetchone()[0]
        self.assertEqual(outbound, 0)

    def test_top_actions_follow_resume_wechat_phone_order_once(self) -> None:
        """三入口按简历、微信、电话次序各点击确认一次，再进入回复步骤。"""
        result, device, _adapter_calls, evidence = self._run(
            authorize_replies=True, top_actions=True, authorize_top_actions=True,
        )
        connection, send_text_calls = evidence
        self._assert_temp_storage(result, device, connection)
        self.assertEqual(
            [(call["signature"]["operation"], call["signature"]["target"])
             for call in device.virtual_calls],
            [
                ("tap", "top_right"), ("tap", "bottom_center"),
                ("tap", "top_center"), ("tap", "bottom_center"),
                ("tap", "top_left"), ("tap", "bottom_center"),
                ("prepare_text_input", "keyboard"), ("tap", "bottom_left"),
                ("input_text", "keyboard"), ("tap", "bottom_right"),
                ("restore_text_input", "keyboard"),
            ],
        )
        self.assertEqual(len(send_text_calls), 1)
        self.assertEqual(
            [call for call in device.calls if call in {
                "tap", "swipe", "long_press", "launch_app", "input_text",
                "prepare_text_input", "restore_text_input", "press_key",
            }],
            [
                "tap", "tap", "tap", "tap", "tap", "tap",
                "prepare_text_input", "tap", "input_text", "tap", "restore_text_input",
            ],
        )
        actions = connection.execute(
            """SELECT id, action_result, decision_value FROM workflow_decisions
               WHERE operation_id = ? AND decision_type = 'graph_action' ORDER BY id""",
            ("synthetic-unread-graph",),
        ).fetchall()
        payloads = [json.loads(row["decision_value"]) for row in actions]
        self.assertEqual(
            [(payload["action_type"], row["action_result"]) for payload, row in zip(payloads, actions)],
            [
                ("unread_resume", "performed"),
                ("unread_wechat_entry", "performed"),
                ("unread_wechat_confirm", "performed"),
                ("unread_phone_entry", "performed"),
                ("unread_phone_confirm", "performed"),
                ("unread_reply_input", "performed"),
                ("unread_reply_send", "performed"),
            ],
        )
        self.assertEqual(result["counts"]["resume_performed"], 1)
        self.assertEqual(result["counts"]["wechat_performed"], 1)
        self.assertEqual(result["counts"]["phone_performed"], 1)
        for index in (0, 2, 4):
            self.assertEqual(
                payloads[index]["transitions"][-1]["evidence"]["status"],
                "requested",
            )
        reply_id = connection.execute(
            """SELECT id FROM workflow_decisions WHERE decision_type = 'hr_reply'
               AND operation_id = ? ORDER BY id LIMIT 1""",
            ("synthetic-unread-graph",),
        ).fetchone()["id"]
        self.assertLess(actions[4]["id"], reply_id)

        denied, denied_device, _calls, denied_evidence = self._run(
            authorize_replies=False, top_actions=True, authorize_top_actions=False,
        )
        denied_connection, _ = denied_evidence
        self._assert_temp_storage(denied, denied_device, denied_connection)
        self.assertEqual(denied_device.virtual_calls, [])
        self.assertFalse(any(call in {"tap", "input_text", "long_press"}
                             for call in denied_device.calls))
        self.assertEqual(
            denied_connection.execute(
                "SELECT COUNT(*) FROM workflow_decisions WHERE decision_type = 'graph_action'",
            ).fetchone()[0],
            0,
        )

    def test_settled_top_actions_skip_review_and_send_reply_directly(self) -> None:
        """五种顶部动作记录已完成时，回放不读顶部帧、不点入口，直接回复。"""

        result, device, adapter_calls, evidence = self._run(
            authorize_replies=True, top_actions=False, authorize_top_actions=True,
            settled_top_actions=True,
        )
        connection, send_text_calls = evidence
        self._assert_temp_storage(result, device, connection)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(len(adapter_calls), 1)
        self.assertEqual(len(send_text_calls), 1)
        # 只出现回复输入/发送序列；顶部入口和确认框一次都不点击。
        self.assertEqual(
            [(call["signature"]["operation"], call["signature"]["target"])
             for call in device.virtual_calls],
            [
                ("prepare_text_input", "keyboard"), ("tap", "bottom_left"),
                ("input_text", "keyboard"), ("tap", "bottom_right"),
                ("restore_text_input", "keyboard"),
            ],
        )
        self.assertEqual(result["counts"]["resume_performed"], 0)
        self.assertEqual(result["counts"]["wechat_performed"], 0)
        self.assertEqual(result["counts"]["phone_performed"], 0)
        seeded = connection.execute(
            "SELECT operation_id, action_result, decision_value FROM workflow_decisions"
            " WHERE workflow_id = ? AND decision_type = 'graph_action'"
            " AND subject_type = 'conversation' AND subject_key = ? ORDER BY id",
            (unread_graph.UNREAD_GRAPH_WORKFLOW_ID, CONVERSATION_KEY),
        ).fetchall()
        self.assertEqual(
            [json.loads(row["decision_value"]).get("action_type") for row in seeded],
            [
                "unread_resume", "unread_wechat_entry", "unread_wechat_confirm",
                "unread_phone_entry", "unread_phone_confirm",
            ],
        )
        self.assertTrue(all(row["action_result"] == "performed" for row in seeded))
        self.assertTrue(all(row["operation_id"] == "synthetic-unread-graph-seed" for row in seeded))
        self.assertEqual(
            connection.execute(
                "SELECT COUNT(*) FROM workflow_decisions WHERE workflow_id = ?"
                " AND decision_type = 'graph_action' AND subject_type = 'conversation'"
                " AND operation_id = 'synthetic-unread-graph'",
                (unread_graph.UNREAD_GRAPH_WORKFLOW_ID,),
            ).fetchone()[0],
            0,
        )
        self.assertEqual(
            connection.execute(
                "SELECT COUNT(*) FROM workflow_decisions WHERE workflow_id = ?"
                " AND decision_type = 'graph_action' AND subject_type = 'message'"
                " AND operation_id = 'synthetic-unread-graph'",
                (unread_graph.UNREAD_GRAPH_WORKFLOW_ID,),
            ).fetchone()[0],
            2,
        )

    def test_unknown_top_entry_is_not_clicked_again_on_rerun(self) -> None:
        """顶部入口点击回报 unknown 后续跑只观察，不重复派发该入口点击。"""
        result, device, _calls, evidence = self._run(
            authorize_replies=False, top_actions=True, authorize_top_actions=True,
            report_top_unknown=True, rerun=True,
        )
        connection, _ = evidence
        self._assert_temp_storage(result, device, connection)
        self.assertEqual(device.calls.count("tap"), 1)
        self.assertEqual(device.write_attempts, [("tap", "top_right", None)])
        row = connection.execute(
            """SELECT action_result, decision_value FROM workflow_decisions
               WHERE decision_type = 'graph_action' AND operation_id = ? ORDER BY id LIMIT 1""",
            ("synthetic-unread-graph",),
        ).fetchone()
        self.assertEqual(row["action_result"], "unknown")

    def test_rejected_delete_requires_authorization_and_retains_local_records(self) -> None:
        """拒绝删除只在授权后运行完整 B4 序列，成功后仍保留本地会话与消息。"""
        denied, denied_device, _calls, denied_evidence = self._run(
            authorize_replies=False, decision_intent="rejected",
        )
        denied_connection, _ = denied_evidence
        self._assert_temp_storage(denied, denied_device, denied_connection)
        self.assertFalse(any(call in {"long_press", "tap"} for call in denied_device.calls))
        denied_row = denied_connection.execute(
            """SELECT action_result, authorized FROM workflow_decisions
               WHERE decision_type = 'rejected_delete'""",
        ).fetchone()
        self.assertEqual((denied_row["action_result"], bool(denied_row["authorized"])),
                         ("not_authorized", False))
        self.assertEqual(len(denied_device.delete_calls), 0)

        result, device, _calls, evidence = self._run(
            authorize_replies=False, decision_intent="rejected",
            authorize_delete_rejected=True,
        )
        connection, _ = evidence
        self._assert_temp_storage(result, device, connection)
        self.assertEqual(
            [(call["signature"]["operation"], call["signature"]["target"])
             for call in device.virtual_calls],
            [
                ("press_key", "system"), ("long_press", "middle_center"),
                ("tap", "middle_center"), ("tap", "bottom_right"),
            ],
            (result, device.calls, device.dump_ui()),
        )
        self.assertEqual(
            [call for call in device.calls if call in {
                "tap", "swipe", "long_press", "launch_app", "input_text",
                "prepare_text_input", "restore_text_input", "press_key",
            }],
            ["press_key", "long_press", "tap", "tap"],
        )
        delete_row = connection.execute(
            """SELECT action_result, authorized FROM workflow_decisions
               WHERE decision_type = 'rejected_delete'""",
        ).fetchone()
        self.assertEqual((delete_row["action_result"], bool(delete_row["authorized"])),
                         ("performed", True))
        self.assertEqual(result["counts"]["rejected_deleted"], 1)
        self.assertEqual(connection.execute(
            "SELECT COUNT(*) FROM hr_conversations WHERE conversation_key = ?",
            (CONVERSATION_KEY,),
        ).fetchone()[0], 1)
        self.assertGreater(connection.execute(
            "SELECT COUNT(*) FROM hr_messages WHERE conversation_key = ?",
            (CONVERSATION_KEY,),
        ).fetchone()[0], 0)

    def test_rejected_delete_unknown_is_not_replayed_and_ambiguous_identity_skips(self) -> None:
        """删除结果 unknown 不二次确认；重复身份行只记 unresolved 并不长按。"""
        result, device, _calls, evidence = self._run(
            authorize_replies=False, decision_intent="rejected",
            authorize_delete_rejected=True, delete_keeps_target=True, rerun=True,
        )
        connection, _ = evidence
        self._assert_temp_storage(result, device, connection)
        self.assertEqual(device.calls.count("long_press"), 1)
        self.assertEqual(device.calls.count("tap"), 3)
        self.assertEqual(device.write_attempts, [
            ("tap", "middle_center", None),
            ("tap", "bottom_right", None),
            ("tap", "middle_center", None),
        ])
        self.assertEqual(
            [(call["signature"]["operation"], call["signature"]["target"])
             for call in device.virtual_calls],
            [
                ("press_key", "system"), ("long_press", "middle_center"),
                ("tap", "middle_center"), ("tap", "bottom_right"),
                ("tap", "middle_center"),
            ],
        )
        self.assertEqual(len([
            call for call in device.virtual_calls
            if call["signature"]["operation"] == "tap"
            and call["signature"]["target"] == "bottom_right"
        ]), 1)
        unknown_rows = connection.execute(
            """SELECT action_result FROM workflow_decisions
               WHERE decision_type = 'rejected_delete'""",
        ).fetchall()
        self.assertEqual([row["action_result"] for row in unknown_rows], ["unknown"])

        skipped, skipped_device, _calls, skipped_evidence = self._run(
            authorize_replies=False, decision_intent="rejected",
            authorize_delete_rejected=True, duplicate_target=True,
        )
        skipped_connection, _ = skipped_evidence
        self._assert_temp_storage(skipped, skipped_device, skipped_connection)
        self.assertEqual(skipped_device.calls.count("press_key"), 1)
        self.assertEqual(skipped_device.calls.count("long_press"), 0)
        self.assertEqual(skipped_device.calls.count("tap"), 0)
        skipped_row = skipped_connection.execute(
            """SELECT action_result, authorized FROM workflow_decisions
               WHERE decision_type = 'rejected_delete'""",
        ).fetchone()
        self.assertEqual((skipped_row["action_result"], bool(skipped_row["authorized"])),
                         ("skipped_identity_unresolved", True))

    def test_rejected_delete_not_performed_does_not_long_press_or_confirm(self) -> None:
        """目标身份可读但行坐标缺失时，B4 返回 not_performed 且不点击删除。"""
        result, device, _calls, evidence = self._run(
            authorize_replies=False, decision_intent="rejected",
            authorize_delete_rejected=True, delete_not_performed=True,
        )
        connection, _ = evidence
        self._assert_temp_storage(result, device, connection)
        self.assertEqual(device.virtual_calls, [
            {
                "from_frame": "synthetic-0", "to_frame": "synthetic-1",
                "signature": {"operation": "press_key", "target": "system", "parameter": "BACK"},
            },
        ])
        self.assertEqual(device.calls.count("long_press"), 0)
        self.assertEqual(device.calls.count("tap"), 0)
        self.assertEqual(len(device.delete_calls), 2)
        rows = connection.execute(
            """SELECT action_result FROM workflow_decisions
               WHERE decision_type = 'rejected_delete' ORDER BY id""",
        ).fetchall()
        self.assertEqual([row["action_result"] for row in rows],
                         ["not_performed", "not_performed"])
        self.assertEqual(result["counts"]["rejected_delete_not_performed"], 1)


    def test_batch_filters_scans_one_conversation_and_restores_entry_state(self) -> None:
        """批量按真实解析扫描，跳过已读且到一条上限后返回并恢复或保留筛选。"""
        for initial_filter in (False, True):
            for authorize_replies in (False, True):
                with self.subTest(initial_filter=initial_filter, authorize_replies=authorize_replies):
                    result, device, adapter_calls, evidence = self._run(
                        batch=True, initial_filter=initial_filter,
                        authorize_replies=authorize_replies,
                    )
                    connection, send_text_calls = evidence
                    self._assert_temp_storage(result, device, connection)
                    self.assertEqual(result["status"], "partial", result)
                    self.assertEqual(result["reason"], "conversation_limit_reached")
                    self.assertEqual(result["final_page"], "messages")
                    self.assertEqual(result["conversation_limit"], 1)
                    self.assertEqual(result["capture_count"], 1)
                    self.assertEqual(adapter_calls, [1])
                    counts = result["counts"]
                    self.assertEqual(counts["opened"], 1)
                    self.assertEqual(counts["decisions"], 1)
                    self.assertEqual(counts["discovered"], 1)
                    self.assertEqual(counts["replies_sent"], int(authorize_replies))
                    self.assertEqual(counts["filter_applied"], int(not initial_filter))
                    self.assertEqual(counts["filter_restored"], int(not initial_filter))
                    opened = device.action_results["open"]
                    self.assertEqual(len(opened), 1)
                    self.assertEqual(opened[0][0][0].contact, CONTACT)
                    self.assertEqual(opened[0][0][0].company, COMPANY)
                    entry_list = device.action_results["read"][0][1]
                    self.assertEqual(entry_list.filter_active, initial_filter)
                    self.assertEqual(
                        [row.unread for row in entry_list.items],
                        [True, True] if initial_filter else [False, True, True],
                    )
                    self.assertEqual(
                        [row.ref.contact for row in entry_list.items],
                        [CONTACT, "合成后续招聘者"] if initial_filter
                        else ["合成已读招聘者", CONTACT, "合成后续招聘者"],
                    )
                    self.assertEqual(connection.execute(
                        "SELECT COUNT(*) FROM hr_messages WHERE direction = 'outbound'",
                    ).fetchone()[0], int(authorize_replies))
                    self.assertEqual(connection.execute(
                        "SELECT COUNT(*) FROM hr_messages WHERE direction = 'inbound'",
                    ).fetchone()[0], 1)
                    hr_rows = connection.execute(
                        "SELECT authorized FROM workflow_decisions WHERE decision_type = 'hr_decision'",
                    ).fetchall()
                    self.assertEqual([bool(row["authorized"]) for row in hr_rows], [authorize_replies])
                    filters = device.action_results["filter"]
                    restores = device.action_results["restore"]
                    self.assertEqual(len(filters), int(not initial_filter))
                    self.assertEqual(len(restores), int(not initial_filter))
                    if not initial_filter:
                        applied = filters[0][1]
                        self.assertTrue(applied.filter_active)
                        self.assertEqual(applied.filter_mode, "unread")
                        self.assertIn("filter_confirm_clicked", applied.status_evidence)
                        self.assertFalse(restores[0][1].filter_active)
                    self.assertEqual(
                        result["runtime_recovery"]["filter_restore"]["status"],
                        "preserved" if initial_filter else "restored",
                    )
                    expected = []
                    if not initial_filter:
                        expected += [("tap", "top_right", None), ("tap", "middle_left", None),
                                     ("tap", "middle_right", None)]
                    expected.append(("tap", "middle_center", None))
                    if authorize_replies:
                        expected += [
                            ("prepare_text_input", "keyboard", None),
                            ("tap", "bottom_left", None), ("input_text", "keyboard", "append"),
                            ("tap", "bottom_right", None), ("restore_text_input", "keyboard", None),
                        ]
                    expected.append(("press_key", "system", "BACK"))
                    if not initial_filter:
                        expected.append(("tap", "top_right", None))
                    self.assertEqual([
                        (call["signature"]["operation"], call["signature"]["target"],
                         call["signature"]["parameter"]) for call in device.virtual_calls
                    ], expected)
                    # 比较所有写尝试，防止未命中转移被工作流捕获后漏报。
                    self.assertEqual([
                        call for call in device.calls
                        if call in {"tap", "swipe", "long_press", "launch_app", "input_text",
                                    "prepare_text_input", "restore_text_input", "press_key"}
                    ], [operation for operation, _target, _parameter in expected])
                    self.assertEqual(device.calls.count("input_text"), int(authorize_replies))
                    self.assertEqual(len(send_text_calls), int(authorize_replies))
                    self.assertEqual(device.send_click_audit, [(1, 2)] if authorize_replies else [])
                    self.assertEqual(device.frame["frame_id"], device.sequence.frame_ids[-1])
                    self.assertIn(
                        'text="取消筛选"' if initial_filter else 'text="筛选"', device.dump_ui(),
                    )

    def test_batch_processes_same_name_contacts_at_two_companies_independently(self) -> None:
        """同名不同公司的两条未读会话在同一批次内分别采集并回复。"""
        result, device, adapter_calls, evidence = self._run(
            batch=True, batch_conversations=2, authorize_replies=True,
        )
        connection, send_text_calls = evidence
        self._assert_temp_storage(result, device, connection)
        self.assertTrue(adapter_calls, (result, adapter_calls))
        self.assertEqual(result["conversation_limit"], 2)
        self.assertEqual(result["capture_count"], 2, result)
        self.assertEqual(result["counts"]["opened"], 2)
        self.assertEqual(result["counts"]["decisions"], 2)
        self.assertEqual(result["counts"]["replies_sent"], 2)
        self.assertEqual(adapter_calls, [1, 1])
        self.assertEqual(len(send_text_calls), 2)
        opened = [row[0][0] for row in device.action_results["open"]]
        self.assertEqual([item.contact for item in opened], [CONTACT, CONTACT])
        self.assertEqual([item.company for item in opened], [COMPANY, "另一家虚构公司"])
        rows = connection.execute(
            "SELECT conversation_key, contact_name, company FROM hr_conversations "
            "ORDER BY conversation_key",
        ).fetchall()
        self.assertEqual(len(rows), 2)
        self.assertEqual({row["company"] for row in rows}, {COMPANY, "另一家虚构公司"})
        self.assertEqual(len({row["conversation_key"] for row in rows}), 2)
        messages = connection.execute(
            "SELECT conversation_key, direction, content FROM hr_messages "
            "ORDER BY conversation_key, direction",
        ).fetchall()
        by_key = {}
        for row in messages:
            by_key.setdefault(row["conversation_key"], {})[row["direction"]] = row["content"]
        self.assertEqual(len(by_key), 2)
        self.assertEqual(
            {tuple(sorted(items.items())) for items in by_key.values()},
            {
                (("inbound", INBOUND), ("outbound", REPLY)),
                (("inbound", "另一条合成入站消息，只属于第二家公司。"),
                 ("outbound", "第二家公司对应的独立合成回复。")),
            },
        )
        self.assertEqual(len(device.action_results["open"]), 2)

    def test_generic_overlay_fields_on_chat_do_not_block_single_reply(self) -> None:
        """普通聊天含通用 tv_desc/tv_reason/btn_go/iv_close 时仍单次输入发送。"""
        result, device, adapter_calls, evidence = self._run(
            authorize_replies=True, generic_fields=True,
        )
        connection, send_text_calls = evidence
        self._assert_temp_storage(result, device, connection)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(adapter_calls, [1])
        self.assertEqual(len(send_text_calls), 1)
        self.assertEqual(device.calls.count("input_text"), 1)
        self.assertEqual(
            [(call["signature"]["operation"], call["signature"]["target"])
             for call in device.virtual_calls],
            [
                ("prepare_text_input", "keyboard"), ("tap", "bottom_left"),
                ("input_text", "keyboard"), ("tap", "bottom_right"),
                ("restore_text_input", "keyboard"),
            ],
        )
        self.assertEqual(connection.execute(
            "SELECT COUNT(*) FROM hr_messages WHERE direction = 'outbound'",
        ).fetchone()[0], 1)
        self.assertEqual(connection.execute(
            "SELECT content FROM hr_messages WHERE direction = 'outbound'",
        ).fetchone()[0], REPLY)
        self.assertIn("synthetic:id/tv_desc", device.dump_ui())


if __name__ == "__main__":
    unittest.main()
