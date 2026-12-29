# 聊天顶部入口

此工作流在当前聊天中单次操作“发简历”“换微信”或“换电话”，不扫描未读列表，也不并入未读批次。命令：

```mermaid
flowchart TD
    START[选择当前聊天与动作] --> READ[读取页面并核对会话]
    READ --> ACTION{命令类型}
    ACTION -->|发简历换微信或换电话| ENTRY{唯一精确入口可用}
    ACTION -->|确认入口| CONFIRM_PAGE[读取弹窗并检查确认类型]
    ACTION -->|取消预览| CANCEL_PAGE[读取并核对可取消预览]
    ENTRY -->|否| FAIL[返回未执行或失败]
    ENTRY -->|是| TAP[点击入口一次]
    TAP --> RESULT{页面结果}
    RESULT -->|出现预览或确认弹窗| WAIT[等待单独确认或取消命令]
    RESULT -->|仍在聊天页或页面改变| UNKNOWN[结果未确认，保留点击事实]
    WAIT --> ACTION
    CONFIRM_PAGE -->|类型符合当前命令| CONFIRM[确认一次]
    CONFIRM_PAGE -->|不匹配或 unknown| UNKNOWN
    CANCEL_PAGE -->|明确可取消| CANCEL[关闭预览]
    CANCEL_PAGE -->|不匹配或 unknown| UNKNOWN
    CONFIRM --> VERIFY[返回并核对会话与结果]
    CANCEL --> VERIFY
    VERIFY -->|可确认| DONE
    VERIFY -->|不可确认或 unknown| UNKNOWN
```

确认弹窗本身不表示交换完成；unknown 保留现场，后续只读核对。

命令：

```powershell
python -m cli workflow chat-shortcut --serial SERIAL --action resume|wechat|phone|confirm-resume|confirm-wechat|confirm-phone|cancel
```

`resume`、`wechat`、`phone` 按聊天顶部精确标签点击一次。`confirm-resume` 只接受简历确认弹窗；`confirm-wechat` 和 `confirm-phone` 只接受交换类确认弹窗，当前不区分弹窗标题对应微信还是电话。确认弹窗或点击确认都不代表对方已接受或交换完成。`cancel` 只关闭明确的取消预览。可用 `--expect-conversation KEY` 在取消后核对原会话。工作流不调用 LLM 或业务数据库；配对页面证据写入本机忽略目录，stdout 为单行脱敏 JSON。

`chat-shortcut --action resume` 仍只按顶部“发简历”入口点击一次，不识别或点击消息流内嵌附件请求卡的“同意”；匹配偏好岗位（`role_fit=matched`）的内嵌同意与已发 holding 待办恢复由未读工作流/`workflow unread-reply --conversation` 在既有岗位、授权和门控下执行（见未读消息实施计划）。

入口含义不清、页面改变或结果未确认时保留点击事实，不自动重放。仅看到确认弹窗不代表操作已完成；“请求中”也不代表对方已接受。真机观察仅用于说明界面可能表现；单次点击、确认/取消、弹窗与内嵌卡区分、unknown 不重放及错误边界由合成测试/回放场景覆盖，真实页面和发送路径只作现场观察，不作为验收通过必要条件。
