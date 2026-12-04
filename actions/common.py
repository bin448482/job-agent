"""定义工作流调用业务动作的公共协议、结果和错误，不访问设备或数据库。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Generic, Protocol, TypeVar


T = TypeVar("T")


class ActionError(Exception):
    """保存动作失败原因及副作用状态，供工作流决定后续处理。"""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        operation_id: str | None = None,
        effect_may_have_occurred: bool = False,
    ) -> None:
        """记录稳定错误码、说明及关联操作；不确定副作用时调用方不能假定未执行。"""

        super().__init__(message)
        self.code = code
        self.operation_id = operation_id
        self.effect_may_have_occurred = effect_may_have_occurred


@dataclass(frozen=True)
class ActionResult(Generic[T]):
    """承载动作数据或结构化失败；失败时 data 可保留已采集的部分结果。"""

    data: T | None = None
    error: ActionError | None = None
    operation_id: str | None = None

    @property
    def ok(self) -> bool:
        """仅在没有动作错误时返回成功；副作用不确定的错误也属于失败。"""

        return self.error is None


class JobAction(Protocol[T]):
    """定义平台无关的职位动作；T 在数据库契约确定后绑定职位模型。"""

    platform: str

    def search_jobs(
        self, query: str, *, operation_id: str, timeout_s: float = 30.0
    ) -> ActionResult[list[T]]:
        """搜索并保存当前可见职位，返回已采集列表，不承诺覆盖全部搜索结果。"""
        ...

    def read_job_detail(
        self, job_id: str, *, operation_id: str, timeout_s: float = 30.0
    ) -> ActionResult[T]:
        """读取并保存指定平台职位详情；job_id 为平台内身份，不是屏幕坐标。"""
        ...

    def claim_job(
        self, job_id: str, *, operation_id: str, timeout_s: float = 30.0
    ) -> ActionResult[T]:
        """执行调用方选中的职位领取动作；具体业务语义待定义，不能等同于投递。"""
        ...


Conversation = TypeVar("Conversation")
Message = TypeVar("Message")


class HRAction(Protocol[Conversation, Message]):
    """定义平台无关的 HR 沟通动作，模型类型由数据库集成阶段绑定。"""

    platform: str

    def list_pending_conversations(
        self, *, operation_id: str, timeout_s: float = 30.0
    ) -> ActionResult[list[Conversation]]:
        """读取并保存当前可见的待处理会话，不将读取行为视为已经回复。"""
        ...

    def read_messages(
        self, conversation_key: str, *, operation_id: str, timeout_s: float = 30.0
    ) -> ActionResult[list[Message]]:
        """读取并保存指定会话的当前可见消息，不承诺返回完整聊天历史。"""
        ...

    def send_reply(
        self,
        conversation_key: str,
        text: str,
        *,
        operation_id: str,
        timeout_s: float = 30.0,
    ) -> ActionResult[Message]:
        """发送调用方提供的正文并保存结果；不确定是否发送时返回明确错误。"""
        ...
