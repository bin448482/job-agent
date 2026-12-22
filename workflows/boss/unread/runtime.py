"""管理单次未读 HR 图运行时的进程内临时数据。"""

from .helpers import *

@dataclass
class _UnreadRuntime:
    """保存图节点共享的已装配依赖；不进入图状态。"""

    ctx: RunContext
    actions: BossActions
    settings: Settings
    profile: Any
    authorize_replies: bool
    authorize_delete_rejected: bool
    authorize_actions: dict[str, bool]
    keyboard_package: str
    decision_adapter: Callable[..., Any] | None
    holding_adapter: Callable[..., Any] | None
    transport: Any
    prompt_dir: str | None
    business_db_path: str | Path
    checkpoint: CheckpointStore
    ui_recovery: UnreadRecovery
    visual: VisualEvidenceStore
    counts: dict[str, int]
    recovery: dict[str, Any]
    max_conversations: int | None
    max_seconds: int | None
    scratch: dict[str, Any] = field(default_factory=dict)
    scratch_order: list[str] = field(default_factory=list)
    # 两个只读分支在不同工作线程中会同时读写本进程 scratch/reviews；
    # 用锁保护这两个内存容器，业务库与证据序号仍只在串行节点使用。
    scratch_lock: Any = field(default_factory=threading.Lock)
    # 本进程内保存含聊天正文/草稿的采集与决定结果；键为不可逆随机句柄，
    # 只出现在图状态的短引用里，绝不进入检查点。
    scratch_limit: int = 32
    # 只读视觉审核结果按证据引用暂存，供串行持久化节点写审核记录；
    # 值含脱敏观察与帧引用，不含聊天正文。
    reviews: dict[str, Any] = field(default_factory=dict)
    # 阶段计时结果；只存枚举阶段、单调起止、耗时/等待与状态，不含正文或路径。
    phase_timings: list[dict[str, Any]] = field(default_factory=list)
    # 顶部联合审核三入口状态按会话暂存，供三个串行动作节点分别消费，避免重复审核。
    top_entries: dict[str, Any] = field(default_factory=dict)
    # 筛选审核期间并发读取的列表；仅供紧随其后的 scan_list 复用，避免二次设备读取。
    prefetched_listing: Any = None
    # 本批次决定中出现的唯一缺失事实键；只计数、不进图状态或检查点。
    pending_fact_keys: set[str] = field(default_factory=set)
    # 最后一个顶部动作完成后的证据帧（按会话键），供最终联合确认复用，
    # 避免在同一聊天页上再采集一次；只存本进程，不进图状态或检查点。
    top_confirm_frame: Any = None
    # 打开会话后与采集上下文共用的同一帧（按会话键暂存）；
    # 只存本进程，不进图状态或检查点。
    chat_open_frame: Any = None
    # 顶部结构检查刚取得的同页证据（会话键、动作类型、配对证据）；
    # 仅供紧随其后的 tap_chat_shortcut 复用，不进入图状态或检查点。
    top_action_before: Any = None
    # 回复发送成功后返回的最终聊天页面与 XML（会话键、页面、XML）；
    # 仅供紧随其后的 return_to 复用，不进入图状态或检查点。
    return_to_before: Any = None

    def owner_ctx(self, state: UnreadGraphState) -> RunContext:
        """返回当前会话事实写入所属的 operation 上下文。"""

        owner = state.get("owner_operation_id") or self.ctx.operation_id
        if owner == self.ctx.operation_id:
            return self.ctx
        return replace(self.ctx, operation_id=owner)

    def put_scratch(self, value: Any) -> str:
        """把含敏感正文的本次运行结果存入本进程存储，返回不可逆随机句柄。"""

        handle = secrets.token_hex(16)
        with self.scratch_lock:
            self.scratch[handle] = value
            self.scratch_order.append(handle)
            while len(self.scratch_order) > self.scratch_limit:
                self.scratch.pop(self.scratch_order.pop(0), None)
        return handle

    def get_scratch(self, handle: str | None) -> Any:
        """按句柄取回本次运行结果；句柄缺失表示进程重启需重算。"""

        if not isinstance(handle, str):
            return None
        with self.scratch_lock:
            return self.scratch.get(handle)

    def drop_scratch(self, handle: str | None) -> None:
        """在持久化完成后释放含敏感正文的本次运行结果。"""

        if not isinstance(handle, str):
            return
        with self.scratch_lock:
            self.scratch.pop(handle, None)
            if handle in self.scratch_order:
                self.scratch_order.remove(handle)

    def put_review(self, frame_ref: str, value: Any) -> None:
        """暂存一次只读审核的脱敏结果，供串行节点写审核记录。"""

        with self.scratch_lock:
            self.reviews[frame_ref] = value

    def pop_review(self, frame_ref: Any) -> Any:
        """取出并移除一次审核结果；供串行持久化节点使用。"""

        with self.scratch_lock:
            return self.reviews.pop(frame_ref, None) if isinstance(frame_ref, str) else None

    def record_phase(
        self, phase: str, started_at: float, status: str, *, wait_ms: float | None = None,
    ) -> None:
        """结束某阶段并追加一条脱敏计时；起点由调用方用真实单调时钟给出。

        只写阶段名、单调起点/终点、毫秒耗时、可选等待毫秒与稳定状态词，不含聊天
        正文、模型原文、截图字节或证据绝对路径。可在工作线程中安全调用。
        """

        ended = time.monotonic()
        entry: dict[str, Any] = {
            "phase": phase,
            "started_at": started_at,
            "ended_at": ended,
            "duration_ms": round((ended - started_at) * 1000.0, 3),
            "status": status,
        }
        if wait_ms is not None:
            entry["wait_ms"] = round(max(0.0, wait_ms), 3)
        with self.scratch_lock:
            self.phase_timings.append(entry)

    def phase_timing_payload(self) -> dict[str, list[dict[str, Any]]]:
        """把阶段计时按阶段名聚合为脱敏字典，供结果 JSON 输出。"""

        grouped: dict[str, list[dict[str, Any]]] = {}
        with self.scratch_lock:
            for entry in self.phase_timings:
                grouped.setdefault(str(entry.get("phase")), []).append(dict(entry))
        return grouped

    def latest_phase_end(self, phases: tuple[str, ...]) -> float | None:
        """返回指定阶段中最近一次结束时刻，用于计算汇合等待。"""

        with self.scratch_lock:
            ends = [
                float(entry["ended_at"])
                for entry in self.phase_timings
                if entry.get("phase") in phases and "ended_at" in entry
            ]
        return max(ends) if ends else None

    def put_top_entries(
        self, conversation_key: str, states: dict[str, Any], *,
        capture_key: Any, evidence_ref: str, overall_route: str,
    ) -> None:
        """按会话暂存联合审核三入口状态，并绑定其依据的采集键、帧引用与整体结论。"""

        with self.scratch_lock:
            self.top_entries[conversation_key] = {
                "states": dict(states), "touched": False,
                "capture_key": capture_key, "evidence_ref": evidence_ref,
                "overall_route": overall_route,
            }

    def get_top_entries(self, conversation_key: Any) -> Any:
        """取回该会话的联合审核缓存（含是否已被后续动作改变页面）。"""

        if not isinstance(conversation_key, str):
            return None
        with self.scratch_lock:
            return self.top_entries.get(conversation_key)

    def mark_top_touched(self, conversation_key: Any) -> None:
        """某顶部入口点击可能已改变页面后，标记缓存授权失效，后续入口须重新核验。"""

        if not isinstance(conversation_key, str):
            return
        with self.scratch_lock:
            cache = self.top_entries.get(conversation_key)
            if isinstance(cache, dict):
                cache["touched"] = True

    def drop_top_entries(self, conversation_key: Any) -> None:
        """会话收尾后释放联合审核缓存，避免跨会话误用旧状态。"""

        if not isinstance(conversation_key, str):
            return
        with self.scratch_lock:
            self.top_entries.pop(conversation_key, None)

    def stash_prefetched_listing(self, listing: Any) -> None:
        """暂存筛选动作或审核期间已读的列表，供紧随其后的 scan_list 一次复用。"""

        with self.scratch_lock:
            self.prefetched_listing = listing

    def take_prefetched_listing(self) -> Any:
        """取出并清空暂存的列表；无暂存时返回 None，调用方回退到正常设备读取。"""

        with self.scratch_lock:
            listing = self.prefetched_listing
            self.prefetched_listing = None
            return listing
