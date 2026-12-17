# 聊天顶部入口

此工作流在当前聊天中单次操作“发简历”“换微信”或“换电话”，不扫描未读列表，也不并入未读批次。命令：

```powershell
python -m cli workflow chat-shortcut --serial SERIAL --action resume|wechat|phone|confirm-resume|confirm-wechat|confirm-phone|cancel
```

`resume`、`wechat`、`phone` 按聊天顶部精确标签点击一次；对应 `confirm-*` 只确认匹配的交换弹窗；`cancel` 只关闭明确的取消预览。可用 `--expect-conversation KEY` 在取消后核对原会话。工作流不调用 LLM 或业务数据库；配对页面证据写入本机忽略目录，stdout 为单行脱敏 JSON。

入口含义不清、页面改变或结果未知时保留点击事实，不自动重放。仅看到确认弹窗不代表交换已完成；“请求中”也不代表对方已接受。实机观察仅用于说明界面可能表现，正式 CLI 流程尚未完成端到端实机验收。
