# 消息 Inbox

Inbox 将最近一次未读同步得到的会话和待办保存在本机 SQLite 中。它是本地快照，不代表手机当前未读状态。

```powershell
python -m cli inbox list --needs-review --format json
python -m cli inbox show ITEM --format json
python -m cli inbox verify ITEM --serial SERIAL
python -m cli inbox reply ITEM --text-file PATH --serial SERIAL
python -m cli inbox dismiss ITEM --reason "无需继续处理"
```

`list` 显示清单；只有 `show` 会向 stdout 输出聊天正文。`verify` 在手机上只读核对，证据不足时待办保持 pending。`reply` 使用 UTF-8 文件原文和换行，命令本身即授权，发送前重新核对目标且最多点击一次；unknown 只保留审计，不重发。`dismiss` 只关闭指定待办，也可用 `--followup-id N` 指定单个 pending 主键，不能批量关闭。

`python -m cli inbox supplement` 可导出待补充问题；用 `--answers-file` 回写答案时，只有明确确认的事实才进入可答画像。补充是本地操作，不发消息，也不自动关闭待办。

清理流程会跳过有 pending 待办的会话。设备命令使用同 serial 的本机互斥锁；锁不提供跨主机排他。Inbox 已实现离线流程，实机验收仅部分完成：正向 verify 与真实发送尚未达成，不能视作完整通过。
