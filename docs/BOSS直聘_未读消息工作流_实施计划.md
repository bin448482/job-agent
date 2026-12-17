# 未读 HR 消息工作流

未读工作流从 BOSS 未读列表发现会话，采集当前可读聊天，保存本地快照，再决定是否执行顶部动作或回复。打开会话会消耗手机端未读状态。入口：

```mermaid
flowchart TD
    START[启动] --> PREFLIGHT[配置画像提示词预检与合成探针]
    PREFLIGHT -->|失败| STOP[不启动工作流]
    PREFLIGHT -->|通过| FILTER[读取页面并应用未读筛选]
    FILTER --> SCAN[读取或复用当前列表视口]
    SCAN --> NEXT{有待处理会话}
    NEXT -->|没有| RESTORE[恢复原筛选并收尾]
    NEXT -->|有| OPEN[打开目标并读取聊天]
    OPEN --> CAPTURE[保存可读快照并审核]
    CAPTURE --> C_RESULT{采集结果}
    C_RESULT -->|页面或身份不可用| PAUSE[暂停并保留现场]
    C_RESULT -->|需要复核或无 HR 入站| REVIEW[记 needs_review 与部分快照]
    REVIEW --> RETURN[返回列表并继续]
    C_RESULT -->|可判断| DECIDE[语义判断并审计]
    DECIDE --> REJECT{明确拒绝}
    REJECT -->|是| AUTH{拒绝删除已授权}
    AUTH -->|是| DELETE[审计后尝试手机端删除]
    AUTH -->|否| RETURN
    DELETE --> D_RESULT{删除结果}
    D_RESULT -->|unknown| D_UNKNOWN[记待核对并只读返回列表]
    D_UNKNOWN --> FILTER_STATE{筛选状态可确认}
    FILTER_STATE -->|是| RETURN
    FILTER_STATE -->|否| PAUSE
    D_RESULT -->|已完成或未执行| RETURN
    REJECT -->|否| TOP[按授权处理顶部入口]
    TOP --> REPLY[按授权核对并单次回复]
    REPLY --> EFFECT{副作用结果}
    EFFECT -->|unknown| UNKNOWN[保留待核对记录，不重放]
    EFFECT -->|已核验或无需动作| RETURN
    UNKNOWN --> RETURN
    RETURN --> SCAN
    RESTORE --> END[输出审计结果]
```

跨会话可复用刚读列表和打开视口以减少重复读取；副作用 unknown 不重放，页面、身份或证据不可用时暂停。

```powershell
python -m cli workflow unread-messages --serial SERIAL [--db PATH] [--max-conversations N]
python -m cli workflow unread-reply --serial SERIAL --conversation CONVERSATION_OR_ITEM
```

未读语义判断需要 `.env` 中的 LLM 配置；启动前会检查配置、画像、提示词和隐私设置，并发送不含业务数据或凭据的固定合成探针。未读是最高优先级，默认不设整批时限；单次设备动作和滚动/恢复仍有界。输出为单行 JSON，不包含聊天正文。

## 授权与动作顺序

打开未读会话即消耗未读状态，所以批量入口的五类动作默认执行：文本回复、发简历、换微信、换电话，以及对语义判断为明确拒绝的会话执行手机端删除。对应的 `--no-authorize-replies`、`--no-authorize-resume`、`--no-authorize-wechat`、`--no-authorize-phone`、`--no-authorize-delete-rejected` 可逐项关闭副作用；关闭后仍保留决策与审计。默认执行和全部关闭的模式均未完成实机验证。

非拒绝会话按发简历、换微信、换电话、文本回复的顺序处理。顶部动作只有在授权且结构/视觉证据通过程序校验后执行；视觉模型只提供观察，不决定授权或下一步。只有当前可确认的 HR 入站可作为回复目标；发送前复核目标和全文，最多点击一次。

## 未知结果与恢复

- 可能已执行但结果不确定的发送、顶部动作或删除记为 `unknown`，保留待核对记录，不自动重放。
- 回复和动作在执行前先写入预留/审计；重启后先根据业务记录和新页面核对目标，不凭旧截图重复点击。
- 页面与身份可读但采集审核无法确认时，保留观察并继续扫描后续会话；没有可判断的 HR 文本入站时记为 `needs_review` 后继续。页面、身份或证据本身不可用时暂停。
- 删除只作用于明确拒绝会话的手机端记录，本地会话与消息记录保留；删除结果 unknown 时只读核对列表，不再删除。
- 目标模式只处理指定的已保存会话，不扫描未读列表或补读完整历史；当前视口无 HR 文本时有界上滑到最近入站视口，再重新确定目标键。

工作流使用持久化状态图和现有 SQLite 业务库。检查点不保存聊天正文、XML 或图片字节；证据留在本机。完整未读流程尚未通过实机验收，合成和离线验证不能代表真实设备验收。性能与审核方案的用户相关结论已合并于本页；更详细的内部过程不再作为当前合同。
