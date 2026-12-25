"""归一会话身份并匹配列表行、计算跨视口重叠引用。"""

from __future__ import annotations

from .models import ConversationRef, ConversationSummary


def conversation_identity(ref: ConversationRef) -> tuple[str, ...] | None:
    """按公司+联系人定位；缺公司但有职位时按联系人+职位定位；再缺职位时按联系人+列表预览 SHA-256 定位。"""

    contact = " ".join((ref.contact or "").split())
    company = " ".join((ref.company or "").split())
    job = " ".join((ref.job or "").split())
    if contact and company:
        return ("fields", company, contact)
    if contact and job:
        return ("job", contact, job)
    if contact and ref.message_id:
        return ("message", contact, ref.message_id)
    return None


def _conversation_overlap(
    before: tuple[ConversationSummary, ...], after: tuple[ConversationSummary, ...]
) -> tuple[tuple[ConversationRef, ...], bool]:
    """返回跨视口唯一可核对的会话身份，并标记身份覆盖是否完整。"""

    before_keys = tuple(conversation_identity(item.ref) for item in before)
    after_keys = tuple(conversation_identity(item.ref) for item in after)
    complete = bool(before_keys and after_keys) and all(
        key is not None
        and before_keys.count(key) == 1
        and after_keys.count(key) == 1
        for key in before_keys + after_keys
    )
    matches = tuple(
        item.ref
        for item, key in zip(before, before_keys)
        if key is not None
        and before_keys.count(key) == 1
        and after_keys.count(key) == 1
    )
    return matches, complete


def matches_conversation_ref(summary: ConversationSummary, ref: ConversationRef | str) -> bool:
    """复用统一会话身份匹配；字段完整度不同的新旧引用可按联系人+预览精确回退匹配，仅联系人字符串保留兼容查找。"""

    if isinstance(ref, str):
        return ref == summary.ref.contact
    identity = conversation_identity(ref)
    if identity is not None and conversation_identity(summary.ref) == identity:
        return True
    # 跨层级回退：旧引用只有预览哈希、当前行已有职位（或反之）时身份层级不同，
    # 仍可用联系人+预览精确匹配；但任一已给出的公司/职位与当前行冲突时不匹配。
    def _norm(value: str | None) -> str:
        """归一联系人、公司与职位字段后比较。"""

        return " ".join((value or "").split())

    target, current = ref, summary.ref
    if not _norm(target.contact) or _norm(target.contact) != _norm(current.contact):
        return False
    if not target.message_id or target.message_id != current.message_id:
        return False
    if _norm(target.company) and _norm(current.company) and _norm(target.company) != _norm(current.company):
        return False
    if _norm(target.job) and _norm(current.job) and _norm(target.job) != _norm(current.job):
        return False
    return True
