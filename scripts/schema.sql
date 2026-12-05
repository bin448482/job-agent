-- job-agent 数据库 Schema
-- 职位、会话、消息、决策、trace 的核心表结构
-- 平台：BOSS 直聘 + 猎聘
-- 不包含工作流状态表（heartbeat/batch/operation/stage）；这些由 Orca Coordinator 管理

-- ============ 职位库 ============

CREATE TABLE jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,

    -- 职位唯一身份
    dedupe_key TEXT NOT NULL UNIQUE,  -- 平台+职位ID/规范化title+company的哈希
    platform TEXT NOT NULL,  -- 'boss' or 'liepin'
    platform_job_id TEXT,  -- 平台原生职位ID（如可得）

    -- 职位基本信息
    title TEXT NOT NULL,
    salary TEXT,  -- "15k-25k"
    company TEXT NOT NULL,
    location TEXT,
    recruiter TEXT,  -- 招聘者或部门

    -- 职位详情与采集状态
    detail_text TEXT,  -- 完整JD文本
    detail_complete BOOLEAN DEFAULT 0,  -- 是否已完整采集

    -- 职位发现与更新
    source_item TEXT,  -- 职位来源标记（new_notice/new_tab/recommended）
    first_seen_at TIMESTAMP NOT NULL,
    last_seen_at TIMESTAMP NOT NULL,

    -- 本机处理痕迹（不用于自动决策，仅作信息）
    last_opened_at TIMESTAMP,
    continue_clicked_at TIMESTAMP,
    communication_note TEXT,  -- 用户备注或决策说明

    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX idx_jobs_platform ON jobs(platform);
CREATE INDEX idx_jobs_company ON jobs(company);
CREATE INDEX idx_jobs_first_seen ON jobs(first_seen_at);


-- 职位列表别名映射（同一职位可能有不同标题显示，需要去重）
CREATE TABLE job_listing_aliases (
    alias_key TEXT PRIMARY KEY,  -- 平台+规范化显示名 的哈希

    listing_title TEXT NOT NULL,
    listing_company TEXT NOT NULL,
    platform TEXT NOT NULL,

    job_id INTEGER NOT NULL,
    FOREIGN KEY (job_id) REFERENCES jobs(id),

    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX idx_job_listing_aliases_job_id ON job_listing_aliases(job_id);


-- 职位发现记录（追踪何时在何处发现了职位）
CREATE TABLE job_discoveries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,

    job_id INTEGER NOT NULL,
    FOREIGN KEY (job_id) REFERENCES jobs(id),

    -- 发现上下文
    operation_id TEXT,  -- 本轮操作ID（若存在）
    discovered_at TIMESTAMP NOT NULL,
    source TEXT NOT NULL,  -- 'new_notice', 'new_tab', 'recommended', 'manual'

    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX idx_job_discoveries_job_id ON job_discoveries(job_id);
CREATE INDEX idx_job_discoveries_discovered_at ON job_discoveries(discovered_at);


-- ============ HR 会话与消息 ============

CREATE TABLE hr_conversations (
    conversation_key TEXT PRIMARY KEY,  -- 平台+稳定会话ID 或 contact+job 的规范化标识

    -- 会话身份
    platform TEXT NOT NULL,  -- 'boss' or 'liepin'
    contact_name TEXT NOT NULL,  -- 招聘者、HR 或公司名
    company TEXT,
    position TEXT,  -- 本次沟通关联的职位
    recruiter_id TEXT,  -- 平台原生ID（如可得）

    -- 会话关联
    job_id INTEGER,
    FOREIGN KEY (job_id) REFERENCES jobs(id),

    -- 会话状态（仅记录观察，不用于决策）
    last_intent TEXT,  -- 最后一条消息的意图（inbound/outbound/system/unknown）
    last_inbound_text TEXT,
    last_outgoing_text TEXT,
    last_outgoing_at TIMESTAMP,
    pending_outgoing_text TEXT,  -- 草稿
    pending_outgoing_at TIMESTAMP,

    -- 时间戳
    created_at TIMESTAMP NOT NULL,
    updated_at TIMESTAMP NOT NULL,
    last_read_at TIMESTAMP,  -- 最后一次读取会话的时间

    UNIQUE(platform, contact_name, job_id)
);
CREATE INDEX idx_hr_conversations_platform ON hr_conversations(platform);
CREATE INDEX idx_hr_conversations_job_id ON hr_conversations(job_id);
CREATE INDEX idx_hr_conversations_updated_at ON hr_conversations(updated_at);


-- 消息记录（文本、卡片、图片、语音）
CREATE TABLE hr_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,

    -- 消息身份
    message_key TEXT NOT NULL UNIQUE,  -- 平台+消息ID 或 规范化内容+时间戳 的哈希
    conversation_key TEXT NOT NULL,
    FOREIGN KEY (conversation_key) REFERENCES hr_conversations(conversation_key),

    platform TEXT NOT NULL,

    -- 消息内容与类型
    direction TEXT NOT NULL,  -- 'inbound', 'outbound', 'system', 'unknown'
    message_type TEXT NOT NULL,  -- 'text', 'card', 'image', 'voice', 'unknown'
    content TEXT,  -- 消息正文或描述

    -- 消息特征（用于识别）
    classification TEXT,  -- 'job_offer', 'question', 'greeting', 'rejection', 'unknown'
    reason_code TEXT,  -- 分类理由（若由 LLM 或规则提供）

    -- 时间与顺序
    observed_at TIMESTAMP NOT NULL,  -- 消息在手机上的时间（如可得）或发现时间
    message_index INTEGER,  -- 同会话内的消息序号（用于排序）

    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX idx_hr_messages_conversation_key ON hr_messages(conversation_key);
CREATE INDEX idx_hr_messages_observed_at ON hr_messages(observed_at);
CREATE INDEX idx_hr_messages_direction ON hr_messages(direction);


-- ============ 决策与用户行为 ============

-- 外部决策记录（Codex/OpenCode/用户 对某次操作的选择）
CREATE TABLE workflow_decisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,

    -- 决策上下文
    operation_id TEXT NOT NULL,  -- 本轮操作 ID
    workflow_id TEXT,  -- 工作流标识（如：handle_unread_hr、new_job_batch）

    -- 决策内容
    decision_type TEXT NOT NULL,  -- 'send_reply', 'delete_conversation', 'skip_job', 'claim_job'
    subject_type TEXT NOT NULL,  -- 'conversation', 'job', 'message'
    subject_key TEXT NOT NULL,  -- 目标的 key（conversation_key / job id / message_key）

    -- 决策结果
    decision_value TEXT,  -- JSON 格式的决策内容（如 {'reply_text': '...', 'reason': '...'}）
    authorized BOOLEAN DEFAULT 0,  -- 用户是否已明确授权
    authorization_note TEXT,  -- 授权说明（如：用户在第 N 轮确认）

    -- 执行结果
    action_taken BOOLEAN DEFAULT 0,  -- 是否已执行
    action_result TEXT,  -- 执行结果（JSON：status/error/evidence）
    action_at TIMESTAMP,

    -- 时间戳
    created_at TIMESTAMP NOT NULL,
    updated_at TIMESTAMP NOT NULL
);
CREATE INDEX idx_workflow_decisions_operation_id ON workflow_decisions(operation_id);
CREATE INDEX idx_workflow_decisions_subject_key ON workflow_decisions(subject_key);
CREATE INDEX idx_workflow_decisions_decision_type ON workflow_decisions(decision_type);


-- ============ 操作日志 ============

-- 本轮操作入口（operation_id 总账）
CREATE TABLE operation_records (
    operation_id TEXT PRIMARY KEY,

    -- 操作上下文
    platform TEXT,  -- 'boss', 'liepin', 或 NULL 表示多平台
    workflow_id TEXT,  -- 调用的工作流ID
    worker_id TEXT,  -- Orca worker ID（如存在）

    -- 时间范围
    started_at TIMESTAMP NOT NULL,
    ended_at TIMESTAMP,

    -- 操作摘要
    action_count INTEGER DEFAULT 0,  -- 执行的动作数
    decisions_count INTEGER DEFAULT 0,  -- 外部决策数
    final_status TEXT,  -- 'completed', 'paused', 'error', 'unknown'
    final_reason TEXT,

    -- 诊断信息
    error_detail TEXT,  -- 若失败，记录错误信息

    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX idx_operation_records_started_at ON operation_records(started_at);


-- ============ Trace 和设备调用详情 ============

-- 详细 trace 记录（ADB/读屏/页面操作）
CREATE TABLE trace_records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,

    -- 追踪关联
    trace_id TEXT NOT NULL,  -- 本次运行的 trace ID（所有 trace 共享）
    operation_id TEXT,  -- 外层操作 ID
    action_name TEXT,  -- 动作名（inspect_page、send_text 等）

    -- 设备调用
    device_call_type TEXT,  -- 'adb', 'uiautomator', 'screenshot', 'ocr'
    device_call_command TEXT,  -- 执行的命令
    device_response TEXT,  -- 返回值或输出（可能较大，考虑压缩）

    -- 结果
    status TEXT NOT NULL,  -- 'success', 'error', 'timeout', 'unknown'
    error_code TEXT,
    error_msg TEXT,

    -- 返回数据
    result_data TEXT,  -- 返回的业务数据（JSON）

    -- 页面状态快照（关键帧）
    page_kind TEXT,  -- 页面分类（首页/职位详情/聊天 等）
    page_snapshot TEXT,  -- 页面HTML或简化描述（大对象，可考虑外存）

    -- 时间戳
    executed_at TIMESTAMP NOT NULL,
    duration_ms INTEGER,  -- 执行耗时（毫秒）

    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX idx_trace_records_trace_id ON trace_records(trace_id);
CREATE INDEX idx_trace_records_operation_id ON trace_records(operation_id);
CREATE INDEX idx_trace_records_action_name ON trace_records(action_name);
CREATE INDEX idx_trace_records_executed_at ON trace_records(executed_at);


-- 页面快照备份（可选，用于离线诊断）
CREATE TABLE page_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,

    trace_id TEXT NOT NULL,
    operation_id TEXT,

    platform TEXT NOT NULL,  -- 'boss', 'liepin'
    page_kind TEXT NOT NULL,
    page_state_json TEXT,  -- PageState 的 JSON 序列化
    screenshot_path TEXT,  -- 本机截图路径（相对或绝对）

    captured_at TIMESTAMP NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX idx_page_snapshots_trace_id ON page_snapshots(trace_id);
CREATE INDEX idx_page_snapshots_platform ON page_snapshots(platform);


-- ============ 数据完整性 ============

-- SQLite 序列表（自动维护）
CREATE TABLE sqlite_sequence (
    name TEXT PRIMARY KEY,
    seq INTEGER
);

-- 视图：当前待处理会话（未读或有待发消息）
CREATE VIEW vw_pending_conversations AS
SELECT
    c.conversation_key,
    c.platform,
    c.contact_name,
    c.company,
    c.position,
    COUNT(CASE WHEN m.direction = 'inbound' THEN 1 END) as unread_inbound_count,
    c.pending_outgoing_text,
    c.last_read_at,
    c.updated_at
FROM hr_conversations c
LEFT JOIN hr_messages m ON c.conversation_key = m.conversation_key
    AND m.created_at > c.last_read_at
WHERE c.pending_outgoing_text IS NOT NULL
    OR COUNT(CASE WHEN m.direction = 'inbound' THEN 1 END) > 0
GROUP BY c.conversation_key;

-- 视图：操作完成摘要
CREATE VIEW vw_operation_summary AS
SELECT
    o.operation_id,
    o.workflow_id,
    o.started_at,
    o.ended_at,
    COUNT(DISTINCT wd.id) as decisions_made,
    COUNT(DISTINCT CASE WHEN wd.action_taken = 1 THEN wd.id END) as actions_executed,
    COUNT(DISTINCT tr.trace_id) as trace_entries,
    o.final_status,
    o.error_detail
FROM operation_records o
LEFT JOIN workflow_decisions wd ON o.operation_id = wd.operation_id
LEFT JOIN trace_records tr ON o.operation_id = tr.operation_id
GROUP BY o.operation_id;
