"""提供绑定第一层设备接口的 BOSS 导航、职位和会话动作入口及统一 trace。"""

from __future__ import annotations

import math
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypeVar

from actions.device.android_adb import AndroidAdbDevice
from actions.device.interface import DeviceError, ScreenSize

from . import cleanup, jobs, messages, navigation, recovery, shortcuts
from .jobs import JobDetail, JobMatchSuggestionRecoveryResult, JobRef, JobSummary
from .messages import (
    ConversationFilterMode, ConversationRef, ConversationSummary, ConversationView,
    ConversationStartResult, SendTextResult,
)
from .types import (
    BossActionError, ChatShortcutResult, ConversationLocation, DeleteConversationResult,
    DialogAcknowledgmentResult, JobsSource, ListPage, MessageLocation,
    NavigationTarget, PageState, RecoveryEvidence,
    validate_swipe_count, validate_swipe_duration_ms, validate_swipe_fraction,
)


_Result = TypeVar("_Result")


class BossActions:
    """以同一个设备绑定、动作预算和 trace 提供 BOSS 业务动作。"""

    def __init__(
        self,
        device: AndroidAdbDevice,
        *,
        boss_package: str = navigation.BOSS_PACKAGE,
    ) -> None:
        """绑定设备 facade，并记录本实例识别 BOSS 使用的包名。"""

        if not isinstance(boss_package, str) or not boss_package.strip():
            raise ValueError("boss_package must be a non-empty string")
        self.device = device
        self.boss_package = boss_package
        self._jobs_source = None
        self._screen_size: ScreenSize | None = None

    def _run_action(
        self,
        name: str,
        timeout_s: float,
        callback: Callable[[float, str], _Result],
        parameters: dict[str, str] | None = None,
    ) -> _Result:
        """为一次业务动作分配 operation ID、总预算与结果 trace。"""

        if isinstance(timeout_s, bool) or not isinstance(timeout_s, (int, float)):
            raise ValueError("timeout_s must be a positive number")
        if not math.isfinite(timeout_s) or timeout_s <= 0:
            raise ValueError("timeout_s must be a positive number")
        trace = self.device.trace
        operation_id = trace.new_operation_id()
        started_at = time.monotonic()
        deadline = started_at + timeout_s
        operation = f"boss.{name}"
        trace.record(
            operation_id=operation_id,
            operation=operation,
            event="start",
            device_alias=self.device.device_alias,
            parameters={"timeout_s": timeout_s, **(parameters or {})},
        )
        try:
            result = callback(deadline, operation_id)
        except BossActionError as error:
            error.trace_id = error.trace_id or trace.trace_id
            error.operation_id = error.operation_id or operation_id
            trace.record(
                level="ERROR",
                operation_id=operation_id,
                operation=operation,
                event="end",
                device_alias=self.device.device_alias,
                status="unknown" if error.effect_may_have_occurred else "failed",
                duration_ms=int((time.monotonic() - started_at) * 1000),
                result_summary={
                    "page_kind": error.page.kind.value if error.page is not None else None,
                    "effect_may_have_occurred": error.effect_may_have_occurred,
                },
                error_type=type(error).__name__,
                error_summary=error.reason,
            )
            if not trace.available:
                error.trace_available = False
                error.trace_error = trace.error
            raise
        except DeviceError as error:
            action_error = BossActionError(
                reason=error.reason,
                page=None,
                trace_id=trace.trace_id,
                operation_id=operation_id,
                effect_may_have_occurred=error.effect_may_have_occurred,
                device_operation_id=error.operation_id,
                trace_available=getattr(error, "trace_available", True),
                trace_error=getattr(error, "trace_error", None),
            )
            trace.record(
                level="ERROR",
                operation_id=operation_id,
                operation=operation,
                event="end",
                device_alias=self.device.device_alias,
                status="unknown" if error.effect_may_have_occurred else "failed",
                duration_ms=int((time.monotonic() - started_at) * 1000),
                result_summary={"effect_may_have_occurred": error.effect_may_have_occurred},
                error_type=type(action_error).__name__,
                error_summary=action_error.reason,
            )
            if not trace.available:
                action_error.trace_available = False
                action_error.trace_error = trace.error
            raise action_error from error
        except Exception as error:
            trace.record(
                level="ERROR",
                operation_id=operation_id,
                operation=operation,
                event="end",
                device_alias=self.device.device_alias,
                status="failed",
                duration_ms=int((time.monotonic() - started_at) * 1000),
                error_type=type(error).__name__,
                error_summary="action_failed",
            )
            raise
        if isinstance(result, PageState):
            page = result
        elif (isinstance(result, tuple) and result
              and isinstance(result[0], PageState)):
            # read_page_snapshot 等同次返回 (PageState, XML) 的动作也记录实际识页结果。
            page = result[0]
        else:
            page = getattr(result, "page", None)
        if not isinstance(page, PageState):
            page = None
        summary = {"page_kind": page.kind.value if page is not None else None}
        if name == "scroll_conversations" and isinstance(result, ListPage):
            summary.update(changed=result.changed, overlap_count=len(result.overlap_refs),
                           bottom_reached=result.bottom_reached, top_reached=result.top_reached)
        if name == "locate_message" and isinstance(result, MessageLocation):
            summary.update(status=result.status, matched_count=result.matched_count)
        if name == "locate_conversation" and isinstance(result, ConversationLocation):
            summary.update(
                status=result.status,
                matched_count=result.matched_count,
                scans=result.scans,
            )
        trace.record(
            operation_id=operation_id,
            operation=operation,
            event="end",
            device_alias=self.device.device_alias,
            status="ok",
            duration_ms=int((time.monotonic() - started_at) * 1000),
            result_summary=summary,
        )
        return result

    def _cached_screen_size(
        self, *, timeout_s: float, parent_operation_id: str | None = None
    ) -> ScreenSize:
        """首次读取并缓存屏幕尺寸，之后同实例复用；读取失败不缓存并照旧抛出。

        缓存只在单个 ``BossActions`` 实例生命周期内有效，因此同一次运行不处理
        屏幕旋转：旋转后旧尺寸与新坐标不符时，动作会因越界报
        ``target_out_of_bounds`` 零点失败，而不是用新尺寸放宽判定。
        """

        if self._screen_size is None:
            self._screen_size = self.device.get_screen_size(
                timeout_s=timeout_s, parent_operation_id=parent_operation_id,
            )
        return self._screen_size

    def inspect_page(self, *, timeout_s: float) -> PageState:
        """读取当前前台和 UI，无法确认的页面保持 unknown。"""

        return self._run_action(
            "inspect_page",
            timeout_s,
            lambda deadline, operation_id: navigation.inspect_page(
                self, deadline=deadline, operation_id=operation_id
            ),
        )

    def read_page_snapshot(self, *, timeout_s: float) -> tuple[PageState, str | None]:
        """只读当前页面及同次 XML，供紧邻导航核对前台后复用。"""

        return self._run_action(
            "read_page_snapshot",
            timeout_s,
            lambda deadline, operation_id: navigation._read_page(
                self, deadline=deadline, operation_id=operation_id
            ),
        )

    def enter_app(self, *, timeout_s: float) -> PageState:
        """必要时启动 BOSS 并返回重新读取的实际页面。"""

        return self._run_action(
            "enter_app",
            timeout_s,
            lambda deadline, operation_id: navigation.enter_app(
                self, deadline=deadline, operation_id=operation_id
            ),
        )

    def open_messages(
        self, *, timeout_s: float, before: tuple[PageState, str | None] | None = None,
    ) -> PageState:
        """核对前台后可复用 before，从已识别页面导航到消息列表并核验。"""

        return self._run_action(
            "open_messages",
            timeout_s,
            lambda deadline, operation_id: navigation.open_messages(
                self, deadline=deadline, operation_id=operation_id, before=before
            ),
        )

    def open_jobs(
        self, source: JobsSource | str, *, timeout_s: float
    ) -> PageState:
        """打开指定来源的职位列表，不把推荐来源冒称新职位。"""

        try:
            normalized_source = JobsSource(source)
        except (TypeError, ValueError) as error:
            raise ValueError("source must be a supported JobsSource") from error
        return self._run_action(
            "open_jobs",
            timeout_s,
            lambda deadline, operation_id: navigation.open_jobs(
                self, normalized_source, deadline=deadline, operation_id=operation_id
            ),
            parameters={"source": normalized_source.value},
        )

    def return_to(
        self,
        target: NavigationTarget | str,
        *,
        timeout_s: float,
        before: tuple[PageState, str | None] | None = None,
    ) -> PageState:
        """返回并验证当前已支持的职位或消息列表目标。

        ``before`` 可选传入紧邻动作刚读到的页面与 XML；核对前台后复用初读，
        失效时回退完整读取。
        """

        return self.return_to_snapshot(
            target, timeout_s=timeout_s, before=before,
        )[0]

    def return_to_snapshot(
        self,
        target: NavigationTarget | str,
        *,
        timeout_s: float,
        before: tuple[PageState, str | None] | None = None,
    ) -> tuple[PageState, str | None]:
        """返回列表并同时返回最终页面与最后读取的 XML。

        结果中的原始 XML 仅供调用方紧邻的列表读取核对复用，不写入 trace。
        """

        try:
            normalized_target = NavigationTarget(target)
        except (TypeError, ValueError) as error:
            raise ValueError("target must be jobs or messages") from error
        return self._run_action(
            "return_to",
            timeout_s,
            lambda deadline, operation_id: navigation.return_to_snapshot(
                self, normalized_target, deadline=deadline, operation_id=operation_id,
                before=before,
            ),
            parameters={"target": normalized_target.value},
        )

    def read_job_list(self, *, timeout_s: float) -> ListPage[JobSummary]:
        """读取推荐职位列表的当前视口并返回采集范围证据。"""

        return self._run_action(
            "read_job_list",
            timeout_s,
            lambda deadline, operation_id: jobs.read_job_list(
                self, deadline=deadline, operation_id=operation_id
            ),
        )

    def scroll_jobs(self, direction: str, *, timeout_s: float) -> ListPage[JobSummary]:
        """按内容方向滚动职位列表一次并读取新视口。"""

        return self._run_action(
            "scroll_jobs",
            timeout_s,
            lambda deadline, operation_id: jobs.scroll_jobs(
                self, direction, deadline=deadline, operation_id=operation_id
            ),
            parameters={"direction": direction},
        )

    def open_job(
        self,
        ref: JobRef,
        *,
        timeout_s: float,
        evidence_dir: str | Path | None = None,
    ) -> JobDetail:
        """按最新职位身份重新定位并读取该职位的有限详情视口。

        evidence_dir 可选，用于本机保存同一次点击前后截图/XML、目标矩形和点击点。
        """

        return self._run_action(
            "open_job",
            timeout_s,
            lambda deadline, operation_id: jobs.open_job(
                self, ref, deadline=deadline, operation_id=operation_id,
                **({"evidence_dir": evidence_dir} if evidence_dir is not None else {}),
            ),
        )

    def read_job_detail(self, *, timeout_s: float) -> JobDetail:
        """读取当前职位详情页，并保留 partial 采集范围。"""

        return self._run_action(
            "read_job_detail",
            timeout_s,
            lambda deadline, operation_id: jobs.read_job_detail(
                self, deadline=deadline, operation_id=operation_id
            ),
        )

    def start_conversation(self, ref: JobRef, *, timeout_s: float) -> ConversationStartResult:
        """从职位详情核验目标并开启或进入该职位对应的沟通会话。"""

        return self._run_action(
            "start_conversation",
            timeout_s,
            lambda deadline, operation_id: messages.start_conversation(
                self, ref, deadline=deadline, operation_id=operation_id
            ),
        )

    def recover_job_match_suggestion(
        self, ref: JobRef, *, timeout_s: float,
    ) -> JobMatchSuggestionRecoveryResult:
        """在遗留 unknown 现场核对职位详情与不匹配建议层并只点击唯一关闭。"""

        return self._run_action(
            "recover_job_match_suggestion",
            timeout_s,
            lambda deadline, operation_id: jobs.recover_job_match_suggestion(
                self, ref, deadline=deadline, operation_id=operation_id
            ),
        )

    def send_text(
        self,
        ref: ConversationRef,
        text: str,
        *,
        keyboard_package: str,
        timeout_s: float,
        resume_verified_draft: bool = False,
        before_send: Any = None,
        on_input_verified: Any = None,
        verify_identity: bool = True,
        replace_verified_draft_sha256: tuple[str, ...] = (),
        required_replace_draft_sha256: str | None = None,
    ) -> SendTextResult:
        """在目标会话核验输入全文，点击一次发送并核验新增我方消息。

        before_send 仅救援 XML 输入歧义；on_input_verified 在点击前记录预留。
        verify_identity=False 时跳过聊天身份核对；机械核验保持不变。
        replace_verified_draft_sha256 仅允许替换调用方已核实的本系统旧自动
        输入草稿哈希；其它已有草稿仍报告 draft_present 并保留。
        required_replace_draft_sha256 是用户显式确认清空的当前观察草稿哈希，
        发送前两次读屏都必须仍精确匹配，否则 draft_present 零输入零点击。
        """

        return self._run_action(
            "send_text",
            timeout_s,
            lambda deadline, operation_id: messages.send_text(
                self, ref, text, keyboard_package=keyboard_package,
                resume_verified_draft=resume_verified_draft,
                before_send=before_send,
                on_input_verified=on_input_verified,
                verify_identity=verify_identity,
                replace_verified_draft_sha256=replace_verified_draft_sha256,
                required_replace_draft_sha256=required_replace_draft_sha256,
                deadline=deadline, operation_id=operation_id,
            ),
            parameters={
                "text_length": len(text) if isinstance(text, str) else None,
                "verify_identity": verify_identity,
            },
        )

    def set_conversation_filter(
        self, mode: ConversationFilterMode | str, *, timeout_s: float,
        before: ListPage[ConversationSummary] | None = None,
    ) -> ListPage[ConversationSummary]:
        """选择会话列表筛选并读取界面实际选中的模式。"""

        return self._run_action(
            "set_conversation_filter",
            timeout_s,
            lambda deadline, operation_id: messages.set_conversation_filter(
                self, mode, deadline=deadline, operation_id=operation_id, before=before
            ),
            parameters={"mode": str(mode.value if isinstance(mode, ConversationFilterMode) else mode)},
        )

    def restore_conversation_filter(
        self, *, original_active: bool, timeout_s: float,
        before: ListPage[ConversationSummary] | None = None,
    ) -> ListPage[ConversationSummary]:
        """可复用 before 恢复原筛选状态；返回核验后的结构视口。"""

        return self._run_action(
            "restore_conversation_filter",
            timeout_s,
            lambda deadline, operation_id: messages.restore_conversation_filter(
                self, original_active=original_active,
                deadline=deadline, operation_id=operation_id,
                before=before,
            ),
            parameters={"original_active": original_active},
        )

    def read_conversation_list(
        self,
        *,
        timeout_s: float,
        include_screenshot: bool = True,
        before: tuple[PageState, str | None] | None = None,
    ) -> ListPage[ConversationSummary]:
        """读取列表结构与分类；include_screenshot 决定是否同时取得视觉未读证据。

        ``before`` 可选传入刚返回列表时读到的页面与 XML；核对前台后复用该 XML，
        仍用新鲜截图完成配对，任一守卫不满足即回退完整读取。
        """

        return self._run_action(
            "read_conversation_list",
            timeout_s,
            lambda deadline, operation_id: messages.read_conversation_list(
                self, deadline=deadline, operation_id=operation_id,
                include_screenshot=include_screenshot, before=before,
            ),
        )

    def scroll_conversations(
        self,
        direction: str,
        *,
        timeout_s: float,
        before: ListPage[ConversationSummary] | None = None,
        swipe_count: int = 1,
        swipe_fraction: float | None = None,
    ) -> ListPage[ConversationSummary]:
        """按内容方向滚动会话列表并读取最终视口。

        ``before`` 可选传入刚消费的当前视口，跳过滚动前的重复读取；不传时行为不变。
        ``swipe_count`` 为 1 到 4 的有界批量手势次数（默认 1）：手势连续执行后
        只读取一个最终视口，供快速归位列表最旧端。``swipe_fraction`` 为 0.1–0.5
        的可选手势跨度比例，供清理跨屏连续性遍历保留相邻视口重叠；不传保持既有
        25%–75% 手势跨度。
        """

        validate_swipe_count(swipe_count)
        validate_swipe_fraction(swipe_fraction)
        parameters: dict[str, Any] = {"direction": direction, "swipe_count": swipe_count}
        if swipe_fraction is not None:
            parameters["swipe_fraction"] = swipe_fraction
        return self._run_action(
            "scroll_conversations",
            timeout_s,
            lambda deadline, operation_id: messages.scroll_conversations(
                self, direction, deadline=deadline, operation_id=operation_id,
                before=before, swipe_count=swipe_count, swipe_fraction=swipe_fraction,
            ),
            parameters=parameters,
        )

    def open_conversation(
        self,
        ref: ConversationRef | str,
        *,
        timeout_s: float,
        listing: ListPage[ConversationSummary] | None = None,
    ) -> ConversationView:
        """按当前会话列表中的可复核身份打开 HR 会话。

        ``listing`` 为调用方刚读取并核对的列表视口；动作层先做一次前台新鲜度
        核对，通过后直接复用行位置打开，跳过整页重读；失效时回退完整读取。
        """

        return self._run_action(
            "open_conversation",
            timeout_s,
            lambda deadline, operation_id: messages.open_conversation(
                self, ref, deadline=deadline, operation_id=operation_id, listing=listing,
            ),
        )

    def delete_conversation(
        self, ref: ConversationRef, *, timeout_s: float,
        before: ListPage[ConversationSummary] | None = None,
    ) -> DeleteConversationResult:
        """按唯一身份长按并删除一个会话，确认一次后核验结果或返回未知。

        ``before`` 为调用方刚消费的列表视口；可用时跳过删除动作阶段 1 的重复整页
        读取与截图，只用一次前台读取确认仍在同一 BOSS 消息页。缺失或不可用时
        保持原有完整读取行为。
        """

        return self._run_action(
            "delete_conversation",
            timeout_s,
            lambda deadline, operation_id: cleanup.delete_conversation(
                self, ref, deadline=deadline, operation_id=operation_id,
                before=before,
            ),
        )

    def read_conversation(self, *, timeout_s: float, expected_ref: ConversationRef | None = None) -> ConversationView:
        """读取当前聊天视口，不声称获得完整历史。"""

        return self._run_action(
            "read_conversation",
            timeout_s,
            lambda deadline, operation_id: messages.read_conversation(
                self, deadline=deadline, operation_id=operation_id, expected_ref=expected_ref
            ),
        )

    def scroll_conversation(
        self,
        direction: str,
        *,
        timeout_s: float,
        expected_ref: ConversationRef | None = None,
        swipe_fraction: float | None = None,
        swipe_duration_ms: int | None = None,
    ) -> ConversationView:
        """按内容方向滚动当前聊天视口一次并返回消息重叠证据。

        ``swipe_fraction``（0.1–0.5）与 ``swipe_duration_ms``（100–2000 毫秒整数）
        可选；历史扫描用更小跨度与更慢拖动保留相邻视口重叠，未传保持既有
        25%–75% 跨度与默认手势时长。
        """

        validate_swipe_fraction(swipe_fraction)
        validate_swipe_duration_ms(swipe_duration_ms)
        parameters: dict[str, Any] = {"direction": direction}
        if swipe_fraction is not None:
            parameters["swipe_fraction"] = swipe_fraction
        if swipe_duration_ms is not None:
            parameters["swipe_duration_ms"] = swipe_duration_ms
        return self._run_action(
            "scroll_conversation",
            timeout_s,
            lambda deadline, operation_id: messages.scroll_conversation(
                self, direction, deadline=deadline, operation_id=operation_id,
                expected_ref=expected_ref, swipe_fraction=swipe_fraction,
                swipe_duration_ms=swipe_duration_ms,
            ),
            parameters=parameters,
        )

    def locate_message(
        self,
        *,
        timeout_s: float,
        ref: ConversationRef | None = None,
        message_key: str | None = None,
        content: str | None = None,
    ) -> MessageLocation:
        """在当前聊天视口只读定位一条消息，不点击、不滚动、不发送。

        ``message_key`` 按消息显式 ID 精确匹配，``content`` 按裁剪后完全相等匹配，
        前者优先；两者都为空时只核对页面与（可选）身份。trace 只记录是否存在
        各条件与结论，不写入消息正文或原始条件文本。
        """

        return self._run_action(
            "locate_message",
            timeout_s,
            lambda deadline, operation_id: messages.locate_message(
                self, ref=ref, message_key=message_key, content=content,
                deadline=deadline, operation_id=operation_id,
            ),
            parameters={
                "has_ref": ref is not None,
                "has_message_key": message_key is not None,
                "has_content": content is not None,
            },
        )

    def locate_conversation(
        self,
        ref: ConversationRef,
        *,
        timeout_s: float,
    ) -> ConversationLocation:
        """在消息列表按会话身份只读定位唯一一行，不点击、不打开、不发送。

        先读一次当前列表，非消息页返回 ``unsupported_page`` 且不翻页；当前页唯一
        命中 ``found``、多行 ``ambiguous``；否则先向较新（``up``）再向较旧
        （``down``）逐页查找至命中、边界、无进展或预算耗尽。trace 只记录结论、
        命中行数与滚动次数，不写入联系人/公司/聊天正文。
        """

        if not isinstance(ref, ConversationRef):
            raise ValueError("ref must be a ConversationRef")
        return self._run_action(
            "locate_conversation",
            timeout_s,
            lambda deadline, operation_id: messages.locate_conversation(
                self, ref=ref, deadline=deadline, operation_id=operation_id,
            ),
            parameters={
                "has_message_id": ref.message_id is not None,
                "has_contact": ref.contact is not None,
            },
        )

    def capture_recovery_evidence(self, *, timeout_s: float) -> RecoveryEvidence:
        """采集当前页面、原始 XML、截图与仅由 XML 推导的可点击候选。"""

        return self._run_action(
            "capture_recovery_evidence",
            timeout_s,
            lambda deadline, operation_id: recovery.capture_evidence(
                self, deadline=deadline, operation_id=operation_id
            ),
        )

    def acknowledge_dialog(
        self,
        candidate_id: str,
        *,
        timeout_s: float,
        expected_label: str | None = None,
    ) -> DialogAcknowledgmentResult:
        """按新鲜弹窗内唯一关闭/知悉目标点击一次，并复核选中语义。"""

        if not recovery.is_valid_candidate_id(candidate_id):
            raise ValueError("candidate_id must match the UiCandidateId contract")
        return self._run_action(
            "acknowledge_dialog",
            timeout_s,
            lambda deadline, operation_id: recovery.acknowledge_dialog(
                self,
                candidate_id,
                deadline=deadline,
                operation_id=operation_id,
                expected_label=expected_label,
            ),
            parameters={"candidate_id": candidate_id},
        )

    def tap_chat_shortcut(
        self,
        action: str,
        *,
        timeout_s: float,
        before: RecoveryEvidence | None = None,
    ) -> ChatShortcutResult:
        """在当前聊天顶部工具栏按精确标签单次点击一个入口。

        ``before`` 可选传入结构检查刚取得的同页证据；核对前台包、Activity、
        聊天页分类与截屏尺寸后复用，任一不满足即回退完整读取。
        """

        return self._run_action(
            "tap_chat_shortcut",
            timeout_s,
            lambda deadline, operation_id: shortcuts.tap_chat_shortcut(
                self, action, deadline=deadline, operation_id=operation_id,
                before=before,
            ),
            parameters={"action": action},
        )

    def tap_inline_attachment_consent(
        self,
        ref: ConversationRef,
        *,
        timeout_s: float,
        before: RecoveryEvidence | None = None,
    ) -> ChatShortcutResult:
        """在当前聊天消息流唯一附件请求卡点击一次「同意」并回报最新页面。

        ``ref`` 用于点击前核对当前聊天身份；``before`` 可选传入刚取得的聊天证据，
        仅在身份、卡片就绪与页面守卫全部通过时复用，任一失效回退完整读取。
        """

        if not isinstance(ref, ConversationRef):
            raise ValueError("ref must be a ConversationRef")
        return self._run_action(
            "tap_inline_attachment_consent",
            timeout_s,
            lambda deadline, operation_id: shortcuts.tap_inline_attachment_consent(
                self, ref, deadline=deadline, operation_id=operation_id,
                before=before,
            ),
        )

    def confirm_chat_shortcut(
        self,
        action: str,
        *,
        timeout_s: float,
        before: RecoveryEvidence | None = None,
    ) -> ChatShortcutResult:
        """在真实弹窗内按唯一确定语义确认一次交换请求。

        ``before`` 可选传入紧邻点击动作刚取得的弹窗证据；核对前台包、Activity、
        弹窗分类与确认语义后复用，任一不满足即回退完整读取。
        """

        return self._run_action(
            "confirm_chat_shortcut",
            timeout_s,
            lambda deadline, operation_id: shortcuts.confirm_chat_shortcut(
                self, action, deadline=deadline, operation_id=operation_id,
                before=before,
            ),
            parameters={"action": action},
        )

    def cancel_chat_shortcut(
        self, *, timeout_s: float, expected_conversation: str | None = None,
    ) -> ChatShortcutResult:
        """按当前页面显式取消入口预览一次，或确认已回到原聊天。"""

        return self._run_action(
            "cancel_chat_shortcut",
            timeout_s,
            lambda deadline, operation_id: shortcuts.cancel_chat_shortcut(
                self,
                deadline=deadline,
                operation_id=operation_id,
                expected_conversation=expected_conversation,
            ),
        )
