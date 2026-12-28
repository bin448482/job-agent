"""构造合成列表、聊天、详情与弹窗的 XML 节点，保留指定属性与层级。"""

from html import escape

_BOSS_RESOURCE_PREFIX = "com.hpbr.bosszhipin:id/"


def node(children=None, **attributes):
    """按给定顺序写出节点属性；class_ 和 resource_id 映射为 Android 属性名。"""
    attrs = "".join(
        f' {key.rstrip("_").replace("_", "-")}="{escape(str(value), quote=True)}"'
        for key, value in attributes.items() if value is not None
    )
    return f"<node{attrs}/>" if children is None else f"<node{attrs}>{children}</node>"


def hierarchy(children, *, bounds=None):
    """包装各类页面正文，可显式指定屏幕 bounds。"""
    attrs = f' bounds="{bounds}"' if bounds is not None else ""
    return f"<hierarchy{attrs}>{children}</hierarchy>"


def list_page(rows, *, header="", resource_id="recyclerView", bounds="[0,370][1080,2218]",
              screen_bounds="[0,0][1080,2400]", footer=""):
    """把显式行和筛选/导航放入唯一可滚动列表，不补造身份或边界标记。"""
    viewport = node(rows, class_="androidx.recyclerview.widget.RecyclerView",
                    resource_id=resource_id, scrollable="true", bounds=bounds)
    return hierarchy(header + viewport + footer, bounds=screen_bounds)


def dialog_page(content, *, resource_id=None, class_name=None, bounds=None):
    """按调用方指定的资源或 Dialog class 包装按钮正文，兼容两种既有弹窗形态。"""
    attributes = {"resource_id": resource_id} if resource_id is not None else {"class_": class_name}
    return hierarchy(node(content, **attributes), bounds=bounds)


def chat_page(header, *, input_attributes, send_attributes, messages="", bounds=None):
    """组合聊天身份、输入框、发送控件与消息流，各控件属性均由用例明确给出。"""
    return hierarchy(header + node(**input_attributes) + node(**send_attributes) + messages,
                     bounds=bounds)


def detail_page(fields, *, viewport_attributes, before="", after=""):
    """把职位字段放入详情视口，保留沟通入口在视口内外的既有布局差异。"""
    return hierarchy(before + node(fields, **viewport_attributes) + after)


def chat_message(
    *, text=None, direction=None, message_type=None, message_id=None, bounds=None,
    resource_id="message_item", content_resource_id="tv_content_text", card=False,
    visible=True, children=None,
):
    """构造单条合成聊天消息，可显式指定方向/类型/稳定 ID/边界或自定义子节点。"""
    attributes = {"resource_id": resource_id}
    if direction is not None:
        attributes["direction"] = direction
    if message_type is not None:
        attributes["type"] = message_type
    if message_id is not None:
        attributes["message-id"] = message_id
    if bounds is not None:
        attributes["bounds"] = bounds
    if not visible:
        attributes["visible_to_user"] = "false"
    if children is not None:
        body = children
    elif card:
        inner = content_resource_id if "/" in content_resource_id else _BOSS_RESOURCE_PREFIX + "ll_card_view"
        body = node(text=text, resource_id=inner) if text is not None else node(resource_id=inner)
    elif text is not None:
        inner = content_resource_id if "/" in content_resource_id else _BOSS_RESOURCE_PREFIX + content_resource_id
        body = node(text=text, resource_id=inner)
    else:
        return node(**attributes)
    return node(body, **attributes)


def chat_viewport(
    messages, *, header="", footer="", bounds="[0,100][1080,2000]",
    screen_bounds="[0,0][1080,2400]",
    resource_id="com.hpbr.bosszhipin:id/mRecycleView",
    class_name="androidx.recyclerview.widget.RecyclerView",
):
    """组合消息流与显式视口/根边界，供裁切、重叠与手势边界场景复用。"""
    if resource_id is None:
        viewport = messages
    else:
        attributes = {"resource_id": resource_id, "scrollable": "true", "bounds": bounds}
        if class_name is not None:
            attributes["class_"] = class_name
        viewport = node(messages, **attributes)
    return hierarchy(header + viewport + footer, bounds=screen_bounds)


def generic_overlay_fields(
    *, desc="合成职位描述摘要", reason="合成推荐理由", btn_go_text="查看详情",
    close_bounds="[942,780][1025,863]", include_desc=True, include_reason=True,
    include_btn_go=True, include_close=True, close_clickable=True,
    resource_prefix=_BOSS_RESOURCE_PREFIX,
):
    """构造聊天或详情页都可能出现的通用 tv_desc/tv_reason/btn_go/iv_close 字段。"""
    parts: list[str] = []
    if include_desc:
        parts.append(node(
            resource_id=resource_prefix + "tv_desc", class_="android.widget.TextView",
            text=desc, bounds="[55,600][900,660]",
        ))
    if include_reason:
        parts.append(node(
            resource_id=resource_prefix + "tv_reason", class_="android.widget.TextView",
            text=reason, bounds="[55,680][900,740]",
        ))
    if include_btn_go:
        parts.append(node(
            resource_id=resource_prefix + "btn_go", class_="android.widget.TextView",
            clickable="true", text=btn_go_text, bounds="[100,780][320,850]",
        ))
    if include_close:
        parts.append(node(
            resource_id=resource_prefix + "iv_close", class_="android.widget.ImageView",
            clickable="true" if close_clickable else "false", bounds=close_bounds,
        ))
    return "".join(parts)


def job_match_suggestion_sheet(
    *, title="与职位要求不匹配", include_title=True, include_close=True,
    close_clickable=True, duplicate_close=False, close_bounds="[942,1797][1025,1880]",
    duplicate_close_bounds="[942,1880][1025,1963]", include_desc=True,
    desc="开聊该职位，得到回复的概率较低，建议完善简历或沟通其他职位",
    include_reason=True, reason="完善产品经理相关工作经验",
    include_btn_go=True, btn_go_text="去补充",
    container_resource_id="cl_match_sheet", include_container=True,
    container_bounds="[0,1700][1080,2350]", resource_prefix=_BOSS_RESOURCE_PREFIX,
):
    """构造“与职位要求不匹配”建议层节点，可参数化标题/关闭按钮与独占容器。"""
    parts: list[str] = []
    if include_title and title is not None:
        parts.append(node(
            resource_id=resource_prefix + "tv_title", class_="android.widget.TextView",
            text=title, bounds="[55,1797][1025,1865]",
        ))
    if include_close:
        parts.append(node(
            resource_id=resource_prefix + "iv_close", class_="android.widget.ImageView",
            clickable="true" if close_clickable else "false", bounds=close_bounds,
        ))
        if duplicate_close:
            parts.append(node(
                resource_id=resource_prefix + "iv_close", class_="android.widget.ImageView",
                clickable="true", bounds=duplicate_close_bounds,
            ))
    if include_desc:
        parts.append(node(
            resource_id=resource_prefix + "tv_desc", class_="android.widget.TextView",
            text=desc, bounds="[55,1900][900,1950]",
        ))
    if include_reason:
        parts.append(node(
            resource_id=resource_prefix + "tv_reason", class_="android.widget.TextView",
            text=reason, bounds="[55,1970][900,2020]",
        ))
    if include_btn_go:
        parts.append(node(
            resource_id=resource_prefix + "btn_go", class_="android.widget.TextView",
            clickable="true", text=btn_go_text, bounds="[851,2032][1025,2109]",
        ))
    content = "".join(parts)
    if not include_container:
        return content
    return node(
        content, resource_id=resource_prefix + container_resource_id,
        class_="android.widget.FrameLayout", bounds=container_bounds,
    )


def inline_attachment_consent_card(
    *, include_title=True, title="我想要一份您的附件简历，您是否同意",
    reject_label="拒绝", reject_clickable=True, consent_label="同意",
    consent_clickable=True, duplicate_consent=False,
    title_bounds="[100,900][900,980]", reject_bounds="[100,1000][500,1100]",
    consent_bounds="[560,1000][960,1100]", duplicate_consent_bounds="[560,1120][960,1220]",
    resource_prefix=_BOSS_RESOURCE_PREFIX,
):
    """构造消息流内嵌附件简历请求卡，可参数化唯一/重复/不可点击「同意」。"""
    title_node = (
        node(resource_id=resource_prefix + "tv_text", text=title, bounds=title_bounds)
        if include_title else ""
    )
    consent = node(
        resource_id=resource_prefix + "tv_dialog_btn_right", text=consent_label,
        clickable="true" if consent_clickable else "false", bounds=consent_bounds,
    )
    if duplicate_consent:
        consent += node(
            resource_id=resource_prefix + "tv_dialog_btn_right", text=consent_label,
            clickable="true", bounds=duplicate_consent_bounds,
        )
    buttons = node(
        node(
            node(
                resource_id=resource_prefix + "tv_dialog_btn_left", text=reject_label,
                clickable="true" if reject_clickable else "false", bounds=reject_bounds,
            ) + consent,
            resource_id=resource_prefix + "ll_two_button_view",
        ),
        resource_id=resource_prefix + "ll_more_button_view",
    )
    return node(
        node(title_node + buttons, resource_id=resource_prefix + "ll_card_view"),
        class_="android.widget.LinearLayout",
    )
