"""提供未读 HR 图节点共享状态操作。"""

from .helpers import *
from .runtime import _UnreadRuntime

class _UnreadNodeBase:
    def __init__(self, runtime: _UnreadRuntime) -> None:
        self.r = runtime
        self._graph_action_holds: list[records.GraphActionHold] = []

    def _track_graph_action_lease(
        self, lease: records.GraphActionLease,
    ) -> records.GraphActionLease:
        """登记本节点取得的执行锁，确保节点所有退出路径都会关闭句柄。"""

        if lease.hold is not None and all(hold is not lease.hold for hold in self._graph_action_holds):
            self._graph_action_holds.append(lease.hold)
        return lease

    def _release_graph_action_holds(self) -> None:
        """在节点完成或异常退出后释放其持有的图动作锁。"""

        holds, self._graph_action_holds = self._graph_action_holds, []
        for hold in holds:
            release = getattr(hold, "release", None)
            if callable(release):
                release()

    def _counts(self) -> dict[str, int]:
        """返回当前运行计数的快照，避免图状态直接引用可变字典。"""

        return dict(self.r.counts)

    def _update_checkpoint(self, stage: str, **fields: Any) -> None:
        """在阶段变化后写入脱敏断点，不复制聊天正文或证据内容。"""

        self.r.checkpoint.update(stage, **fields)

    def _bump(self, key: str, amount: int = 1) -> None:
        """累加一个可能不在初始计数键内的运行计数，避免 KeyError 中断图。"""

        self.r.counts[key] = self.r.counts.get(key, 0) + amount

    def _bump_locked(self, key: str, amount: int = 1) -> None:
        """线程安全地累加视觉计数；并行只读分支在工作线程中也会调用。"""

        lock = getattr(self.r, "scratch_lock", None)
        if lock is None:
            self.r.counts[key] = self.r.counts.get(key, 0) + amount
            return
        with lock:
            self.r.counts[key] = self.r.counts.get(key, 0) + amount

    def _visual_mode(self) -> str:
        """返回本次运行的视觉审核策略；缺省按 fallback 处理，兼容无该字段的旧替身。"""

        return str(getattr(self.r.settings, "visual_review_mode", "fallback") or "fallback")

    def _visual_skip(self, *, determinate: bool) -> bool:
        """判断是否跳过本次视觉审核，并记录脱敏计数。

        ``fallback`` 下结构证据已能给出确定结论时跳过模型（计入 ``visual_review_skipped``），
        结构未知/歧义时回退到模型（计入 ``visual_review_fallback``）；``always`` 一律调用。
        """

        if self._visual_mode() == "always":
            return False
        if determinate:
            self._bump_locked("visual_review_skipped")
            return True
        self._bump_locked("visual_review_fallback")
        return False

    def _mark_partial(self, reason: str) -> None:
        """只要没有暂停，就把未覆盖/未授权等结束原因记为 partial。"""

        if self.r.counts.get("_status") != "paused":
            self.r.counts["_status"] = "partial"
            self.r.counts["_reason_text"] = reason

    def _set_pause(self, reason: str, page: str | None = None) -> None:
        """记录暂停终态原因；后续收尾保留根 operation 供重启复用。"""

        self.r.counts["_status"] = "paused"
        self.r.counts["_reason_text"] = reason
        if page:
            self.r.counts["_page"] = page

