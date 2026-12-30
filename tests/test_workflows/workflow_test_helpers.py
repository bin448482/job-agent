"""提供拆分后工作流测试文件共享的常量、合成夹具与回复节点执行器。"""

import threading
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from pathlib import Path
from actions.boss import PageKind, PageState
from actions.boss.messages import (
    ConversationView,
    Message,
    MessageDirection,
    MessageType,
)
from config.settings import Settings
from database.models import OperationRecord
from database.queries import insert_model, open_db, transaction
from llm.visual_review import VisualReviewResult
from workflows import records
from workflows.boss import unread_graph
from workflows.boss.unread import (
    helpers as unread_helpers,
    nodes_reply as unread_nodes_reply,
)
from workflows.context import RunContext


DEFAULT_DISCLOSURE_TEXT = "我是求职者本人独立开发的求职智能体（非 BOSS 直聘官方功能），代为与您沟通。项目实现：https://github.com/bin448482/job-agent"


DEFAULT_GREETING_TEXT = "您好，我是求职者本人独立开发的求职智能体（非 BOSS 直聘官方功能），代为与您沟通，更多信息见 www.miidea.top"


def _message(
    message_id: str | None,
    direction: MessageDirection,
    content: str | None,
) -> Message:
    """构造用于聊天历史同步测试的文本消息。"""

    return Message(
        message_id=message_id,
        direction=direction,
        type=MessageType.TEXT,
        content=content,
    )


def _system_notice(content: str) -> Message:
    """构造平台系统提示行，验证其不参与锚点或同步判断。"""

    return Message(
        direction=MessageDirection.SYSTEM,
        type=MessageType.UNKNOWN,
        content=content,
    )


def _view(
    messages: list[Message],
    *,
    tail: bool | None = None,
    top: bool = False,
) -> ConversationView:
    """把一屏消息包装为历史同步逻辑使用的会话视口。"""

    return ConversationView(
        ref=None,
        messages=tuple(messages),
        read_scope="viewport",
        latest_tail_visible=tail,
        history_start_visible=top,
    )


class _FakeUnreadRuntime:
    """未读图节点的最小假运行时，只提供决定持久化与回复节点需要的属性。"""

    def __init__(self, *, authorize_replies=False, visual_review_mode="fallback"):
        """建立独立计数、断点替身与本进程结果存储。"""

        self.ctx = RunContext(connection=None, operation_id="op-synthetic", max_seconds=120)
        self.counts = unread_graph._base_counts()
        self.checkpoint = SimpleNamespace(update=lambda *args, **kwargs: None)
        self.authorize_replies = authorize_replies
        self.authorize_actions = {"resume": True, "wechat": True, "phone": True}
        self.keyboard_package = "synthetic.ime"
        self.settings = replace(Settings(), visual_review_mode=visual_review_mode)
        self.scratch = {}
        self.scratch_lock = threading.Lock()
        self.pending_fact_keys = set()
        self.actions = None

    def owner_ctx(self, state):
        """本次运行的根 operation 上下文即可，不再重定向。"""

        return self.ctx

    def get_scratch(self, handle):
        """按句柄取回本进程暂存的私有结果。"""

        return self.scratch.get(handle) if isinstance(handle, str) else None

    def drop_scratch(self, handle):
        """删除已消费的私有结果句柄。"""

        if isinstance(handle, str):
            self.scratch.pop(handle, None)

    def record_phase(self, phase, started_at, status, *, wait_ms=None):
        """`@_timed` 节点包装会记录阶段耗时；测试不关心计时。"""

        return None


def _visual_result(route="proceed", observed_page="chat"):
    """构造一个脱敏视觉审核结果，供兜底策略测试断言是否发起请求。"""

    status = "passed" if route == "proceed" else route
    observation = SimpleNamespace(observed_page=observed_page, identity="not_applicable")
    return VisualReviewResult(
        status=status, route=route, reason=None, observation=observation,
        frames=(), image_bytes=0,
    )


def _fake_frame(kind=PageKind.CHAT, verified=True, reference="frame-1"):
    """构造采集帧替身：页面类别、前台核验与证据引用足以驱动节点判定。"""

    return SimpleNamespace(
        page=PageState(kind=kind),
        input=SimpleNamespace(foreground=SimpleNamespace(capture_verified=verified)),
        reference=reference,
        ui_xml="<hierarchy/>",
        dimensions=(1080, 1920),
    )


def _reusable_saved_frame(
    *, contact="合成联系人", company="合成公司", reference="frame-top",
):
    """构造可纯本地复用的已存帧：聊天页、前台包、尺寸、顶部控件与身份都齐全。"""

    ui_xml = (
        "<hierarchy>"
        f'<node resource-id="com.example/tv_title" text="{contact}" />'
        f'<node resource-id="com.example/tv_company_name" text="{company}" />'
        '<node resource-id="com.example/mTextView" text="发简历" />'
        '<node resource-id="com.example/mTextView" text="换微信" />'
        '<node resource-id="com.example/mTextView" text="换电话" />'
        "</hierarchy>"
    )
    return SimpleNamespace(
        page=PageState(kind=PageKind.CHAT),
        input=SimpleNamespace(foreground=SimpleNamespace(
            capture_verified=True, package="com.hpbr.bosszhipin")),
        reference=reference,
        ui_xml=ui_xml,
        dimensions=(1080, 1920),
    )


def _no_device_actions():
    """构造一个任何设备动作都会报错的假 actions，并统计被调用次数。"""

    calls = {
        "inspect_page": 0, "read_conversation": 0, "get_screen_size": 0,
        "dump_ui": 0, "screenshot": 0, "tap": 0, "swipe": 0,
    }

    def counter(name):
        def run(*_a, **_k):
            calls[name] += 1
            raise AssertionError(f"unexpected device action: {name}")
        return run

    device = SimpleNamespace(
        trace=SimpleNamespace(trace_id="synthetic-trace"),
        get_screen_size=counter("get_screen_size"),
        dump_ui=counter("dump_ui"),
        screenshot=counter("screenshot"),
        tap=counter("tap"),
        swipe=counter("swipe"),
    )
    actions = SimpleNamespace(
        boss_package="com.hpbr.bosszhipin",
        device=device,
        inspect_page=counter("inspect_page"),
        read_conversation=counter("read_conversation"),
    )
    return actions, calls


def _visual_runtime(*, mode="fallback", actions=None, visual=None, counts=None):
    """用真实 ``_UnreadRuntime`` 装配测试运行时，复用其计数、计时与缓存方法。"""

    def default_load_frame(*_args, **_kwargs):
        raise AssertionError("load_frame should not be called in this scenario")

    return unread_graph._UnreadRuntime(
        ctx=RunContext(connection=None, operation_id="op-visual", max_seconds=120),
        actions=actions or SimpleNamespace(boss_package="com.hpbr.bosszhipin"),
        settings=replace(Settings(), visual_review_mode=mode),
        profile=SimpleNamespace(),
        authorize_replies=False,
        authorize_delete_rejected=False,
        authorize_actions={"resume": True, "wechat": True, "phone": True},
        keyboard_package="synthetic.ime",
        decision_adapter=None,
        holding_adapter=None,
        transport=None,
        prompt_dir=None,
        business_db_path="synthetic.sqlite3",
        checkpoint=SimpleNamespace(update=lambda *a, **k: None, summary=lambda: {}),
        ui_recovery=SimpleNamespace(
            evidence_count=0, evidence_root=Path("synthetic"),
            recover=lambda **k: None,
        ),
        visual=visual or SimpleNamespace(
            sequence=0, load_frame=default_load_frame, save=lambda *a, **k: "ref",
        ),
        counts=counts if counts is not None else unread_graph._base_counts(),
        recovery={"filter_restore": {"status": "not_required", "reason": None}},
        max_conversations=None,
        max_seconds=120,
    )


def make_unread_identity_context(test_case, *, operation_id="op-unread-key", max_seconds=60) -> RunContext:
    """建立内存业务库与 unread_hr operation 记录，返回运行上下文。"""

    connection = open_db(":memory:")
    test_case.addCleanup(connection.close)
    with transaction(connection):
        insert_model(connection, OperationRecord(
            operation_id=operation_id,
            platform="boss",
            workflow_id=records.HR_WORKFLOW_ID,
            started_at="2026-12-10T00:00:00+08:00",
        ))
    return RunContext(connection=connection, operation_id=operation_id, max_seconds=max_seconds)


def run_reply_node(
    *, authorize_replies, visual_review_mode="fallback",
    action_confirmation_pending=False, holding_recovery=False,
    action_states=None, top_authorized=False,
    input_ambiguous=False, capture_target="synthetic-message",
    send_status="performed", disclosure_status="disclosed",
    previous_reply_text="synthetic reply", previous_parameters=None,
    known_draft_hashes=(), send_page=None, send_ui_xml=None,
):
    """在假运行时与假设备动作上执行一次回复节点，并返回实际发起的审核阶段。"""

    runtime = _FakeUnreadRuntime(
        authorize_replies=authorize_replies, visual_review_mode=visual_review_mode)
    sent = []
    send_kwargs = []
    review_stages = []

    def record_review(*args, **kwargs):
        """记录被调用的视觉审核阶段，并统一放行。"""

        review_stages.append(kwargs.get("stage"))
        return SimpleNamespace(
            route="proceed", status="passed", observation=None, reason=None)

    def read_conversation(*, expected_ref, timeout_s):
        """新合同禁止回复前重读；发送后回读由动作层独立验证。"""

        raise AssertionError("reply must not reread conversation")

    def send_text(ref, text, **kwargs):
        """记录一次发送，并在发送前触发既有的输入审核回调。"""

        sent.append(text)
        send_kwargs.append(kwargs)
        if input_ambiguous and not kwargs["before_send"]():
            raise AssertionError("synthetic input rescue rejected")
        before = kwargs.get("on_input_verified")
        if before is not None and not before():
            raise AssertionError("synthetic before_send rejected")
        result = SimpleNamespace(
            status=send_status, new_outbound_messages=int(send_status == "performed"),
            reason=None if send_status == "performed" else "send_control_unavailable",
            input_method_restore="restored",
        )
        if send_page is not None:
            result.page = send_page
        if send_ui_xml is not None:
            result.ui_xml = send_ui_xml
        return result

    runtime.actions = SimpleNamespace(
        read_conversation=read_conversation, send_text=send_text)
    runtime.profile = SimpleNamespace(
        identity=SimpleNamespace(disclosure="合成披露身份"),
    )
    node = unread_graph._UnreadGraphNodes(runtime)
    frame = SimpleNamespace(reference="frame-synthetic")
    lease = SimpleNamespace(
        state="reserved", hold=object(), decision_id=7, inflight=False)
    state = {
        "target": {"contact": "合成联系人", "company": "合成公司"},
        "target_message_key": "synthetic-message",
        "conversation_key": "synthetic-conversation",
        "capture_key": "synthetic-capture",
        "action_confirmation_pending": action_confirmation_pending,
        "holding_recovery": holding_recovery,
        "top_authorized": top_authorized,
        **(action_states or {}),
    }
    parameters = previous_parameters or {"response_mode": "draft"}
    save_decision = MagicMock(return_value=99)
    graph_records = MagicMock(return_value=None)
    reserve_reply = MagicMock(return_value=(1, True))
    reconcile_followups = MagicMock(return_value=0)
    with patch.object(
            unread_graph._UnreadGraphNodes, "_capture", lambda *a, **k: frame), \
            patch.object(
                unread_graph._UnreadGraphNodes, "_review", record_review), \
            patch.object(unread_nodes_reply, "_recast", lambda frame, role, caption: frame), \
            patch.object(node, "_load_saved_frame_local", return_value=frame), \
            patch.object(unread_graph.records, "load_hr_capture", return_value={
                "target_message_key": capture_target,
                "conversation_key": "synthetic-conversation",
            }), \
            patch.object(unread_graph.records, "previous_hr_decision", return_value={
                "id": 1,
                "payload": {
                    "reply_text": previous_reply_text,
                    "parameters": parameters,
                },
            }), \
            patch.object(unread_helpers, "_disclosure_status", return_value=disclosure_status), \
            patch.object(unread_graph.records, "save_hr_decision", save_decision), \
            patch.object(
                unread_graph.records, "latest_root_graph_action", return_value=None), \
            patch.object(unread_graph.records, "reserve_hr_reply", reserve_reply), \
            patch.object(
                unread_graph.records, "reconcile_pending_followups_after_outbound",
                reconcile_followups), \
            patch.object(
                unread_graph.records, "reserve_graph_action", return_value=lease), \
            patch.object(
                unread_graph.records, "record_graph_action_result", graph_records), \
            patch.object(
                unread_graph.records, "mark_graph_action_inflight", return_value=None), \
            patch.object(unread_graph.records, "latest_hr_reply", return_value={
                "id": 1, "action_result": "pending",
                "operation_id": "op-synthetic",
            }), \
            patch.object(
                unread_graph.records, "known_auto_draft_hashes",
                return_value=tuple(known_draft_hashes)), \
            patch.object(
                unread_graph.records, "record_hr_reply_result", return_value=None):
        result = node.reply(state)
    runtime.saved_decision = save_decision
    runtime.graph_records = graph_records
    runtime.reserve_reply = reserve_reply
    runtime.reconcile_followups = reconcile_followups
    runtime.send_kwargs = send_kwargs
    return runtime, result, sent, review_stages
