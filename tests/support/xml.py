"""构造合成列表、聊天、详情与弹窗的 XML 节点，保留指定属性与层级。"""

from html import escape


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
