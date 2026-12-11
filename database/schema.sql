-- job-agent core schema for BOSS and Liepin data.
-- This file is intentionally executable with sqlite3 :memory: < schema.sql.

PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY,
    dedupe_key TEXT NOT NULL UNIQUE,
    platform TEXT NOT NULL CHECK (platform IN ('boss', 'liepin')),
    platform_job_id TEXT,
    title TEXT NOT NULL,
    salary TEXT,
    company TEXT NOT NULL,
    location TEXT,
    recruiter TEXT,
    detail_text TEXT,
    detail_complete INTEGER NOT NULL DEFAULT 0 CHECK (detail_complete IN (0, 1)),
    source_item TEXT,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    last_opened_at TEXT,
    continue_clicked_at TEXT,
    communication_note TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S+08:00', 'now', '+8 hours')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S+08:00', 'now', '+8 hours'))
);
CREATE INDEX IF NOT EXISTS idx_jobs_platform ON jobs(platform);
CREATE INDEX IF NOT EXISTS idx_jobs_company ON jobs(company);
CREATE INDEX IF NOT EXISTS idx_jobs_first_seen ON jobs(first_seen_at);

CREATE TABLE IF NOT EXISTS job_listing_aliases (
    alias_key TEXT PRIMARY KEY,
    listing_title TEXT NOT NULL,
    listing_company TEXT NOT NULL,
    platform TEXT NOT NULL CHECK (platform IN ('boss', 'liepin')),
    job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S+08:00', 'now', '+8 hours')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S+08:00', 'now', '+8 hours'))
);
CREATE INDEX IF NOT EXISTS idx_job_listing_aliases_job_id ON job_listing_aliases(job_id);

CREATE TABLE IF NOT EXISTS job_discoveries (
    id INTEGER PRIMARY KEY,
    job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    operation_id TEXT,
    discovered_at TEXT NOT NULL,
    source TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S+08:00', 'now', '+8 hours'))
);
CREATE INDEX IF NOT EXISTS idx_job_discoveries_job_id ON job_discoveries(job_id);
CREATE INDEX IF NOT EXISTS idx_job_discoveries_discovered_at ON job_discoveries(discovered_at);

CREATE TABLE IF NOT EXISTS hr_conversations (
    conversation_key TEXT PRIMARY KEY,
    platform TEXT NOT NULL CHECK (platform IN ('boss', 'liepin')),
    contact_name TEXT NOT NULL,
    company TEXT,
    position TEXT,
    recruiter_id TEXT,
    job_id INTEGER REFERENCES jobs(id) ON DELETE SET NULL,
    last_intent TEXT,
    last_inbound_text TEXT,
    last_outgoing_text TEXT,
    last_outgoing_at TEXT,
    pending_outgoing_text TEXT,
    pending_outgoing_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    last_read_at TEXT,
    UNIQUE (platform, contact_name, job_id)
);
CREATE INDEX IF NOT EXISTS idx_hr_conversations_platform ON hr_conversations(platform);
CREATE INDEX IF NOT EXISTS idx_hr_conversations_job_id ON hr_conversations(job_id);
CREATE INDEX IF NOT EXISTS idx_hr_conversations_updated_at ON hr_conversations(updated_at);

CREATE TABLE IF NOT EXISTS hr_messages (
    id INTEGER PRIMARY KEY,
    message_key TEXT NOT NULL UNIQUE,
    conversation_key TEXT NOT NULL REFERENCES hr_conversations(conversation_key) ON DELETE CASCADE,
    platform TEXT NOT NULL CHECK (platform IN ('boss', 'liepin')),
    direction TEXT NOT NULL CHECK (direction IN ('inbound', 'outbound', 'system', 'unknown')),
    message_type TEXT NOT NULL CHECK (message_type IN ('text', 'card', 'image', 'voice', 'unknown')),
    content TEXT,
    classification TEXT,
    reason_code TEXT,
    observed_at TEXT NOT NULL,
    message_index INTEGER,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S+08:00', 'now', '+8 hours')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S+08:00', 'now', '+8 hours'))
);
CREATE INDEX IF NOT EXISTS idx_hr_messages_conversation_key ON hr_messages(conversation_key);
CREATE INDEX IF NOT EXISTS idx_hr_messages_conversation_observed ON hr_messages(conversation_key, observed_at);
CREATE INDEX IF NOT EXISTS idx_hr_messages_observed_at ON hr_messages(observed_at);
CREATE INDEX IF NOT EXISTS idx_hr_messages_direction ON hr_messages(direction);

CREATE TABLE IF NOT EXISTS operation_records (
    operation_id TEXT PRIMARY KEY,
    platform TEXT CHECK (platform IS NULL OR platform IN ('boss', 'liepin')),
    workflow_id TEXT,
    worker_id TEXT,
    started_at TEXT NOT NULL,
    ended_at TEXT,
    action_count INTEGER NOT NULL DEFAULT 0,
    decisions_count INTEGER NOT NULL DEFAULT 0,
    final_status TEXT,
    final_reason TEXT,
    error_detail TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S+08:00', 'now', '+8 hours'))
);
CREATE INDEX IF NOT EXISTS idx_operation_records_started_at ON operation_records(started_at);

CREATE TABLE IF NOT EXISTS workflow_decisions (
    id INTEGER PRIMARY KEY,
    operation_id TEXT NOT NULL REFERENCES operation_records(operation_id) ON DELETE CASCADE,
    workflow_id TEXT,
    decision_type TEXT NOT NULL,
    subject_type TEXT NOT NULL CHECK (subject_type IN ('conversation', 'job', 'message', 'capture')),
    subject_key TEXT NOT NULL,
    decision_value TEXT,
    -- authorized 仅表示该条决定被显式授权；CLI 默认执行不会回填该位，执行事实看 action_taken。
    authorized INTEGER NOT NULL DEFAULT 0 CHECK (authorized IN (0, 1)),
    authorization_note TEXT,
    action_taken INTEGER NOT NULL DEFAULT 0 CHECK (action_taken IN (0, 1)),
    action_result TEXT,
    action_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_workflow_decisions_operation_id ON workflow_decisions(operation_id);
CREATE INDEX IF NOT EXISTS idx_workflow_decisions_subject ON workflow_decisions(subject_type, subject_key);
CREATE INDEX IF NOT EXISTS idx_workflow_decisions_decision_type ON workflow_decisions(decision_type);
CREATE INDEX IF NOT EXISTS idx_workflow_decisions_type_subject ON workflow_decisions(decision_type, subject_key);
CREATE INDEX IF NOT EXISTS idx_workflow_decisions_type_result ON workflow_decisions(decision_type, action_result);

CREATE TABLE IF NOT EXISTS trace_records (
    id INTEGER PRIMARY KEY,
    trace_id TEXT NOT NULL,
    operation_id TEXT REFERENCES operation_records(operation_id) ON DELETE SET NULL,
    action_name TEXT,
    device_call_type TEXT,
    device_call_command TEXT,
    device_response TEXT,
    status TEXT NOT NULL CHECK (status IN ('success', 'error', 'timeout', 'unknown')),
    error_code TEXT,
    error_msg TEXT,
    result_data TEXT,
    page_kind TEXT,
    page_snapshot TEXT,
    executed_at TEXT NOT NULL,
    duration_ms INTEGER,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S+08:00', 'now', '+8 hours'))
);
CREATE INDEX IF NOT EXISTS idx_trace_records_trace_id ON trace_records(trace_id);
CREATE INDEX IF NOT EXISTS idx_trace_records_operation_id ON trace_records(operation_id);
CREATE INDEX IF NOT EXISTS idx_trace_records_action_name ON trace_records(action_name);
CREATE INDEX IF NOT EXISTS idx_trace_records_executed_at ON trace_records(executed_at);

CREATE TABLE IF NOT EXISTS page_snapshots (
    id INTEGER PRIMARY KEY,
    trace_id TEXT NOT NULL,
    operation_id TEXT REFERENCES operation_records(operation_id) ON DELETE SET NULL,
    platform TEXT NOT NULL CHECK (platform IN ('boss', 'liepin')),
    page_kind TEXT NOT NULL,
    page_state_json TEXT,
    screenshot_path TEXT,
    captured_at TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S+08:00', 'now', '+8 hours'))
);
CREATE INDEX IF NOT EXISTS idx_page_snapshots_trace_id ON page_snapshots(trace_id);
CREATE INDEX IF NOT EXISTS idx_page_snapshots_operation_id ON page_snapshots(operation_id);
CREATE INDEX IF NOT EXISTS idx_page_snapshots_platform ON page_snapshots(platform);

-- A conversation is pending when it has a draft or inbound messages newer than
-- the last read timestamp. HAVING keeps the aggregate out of the WHERE clause.
CREATE VIEW IF NOT EXISTS vw_pending_conversations AS
SELECT
    c.conversation_key,
    c.platform,
    c.contact_name,
    c.company,
    c.position,
    SUM(CASE
        WHEN m.direction = 'inbound'
         AND (c.last_read_at IS NULL OR m.created_at > c.last_read_at)
        THEN 1 ELSE 0 END
    ) AS unread_inbound_count,
    c.pending_outgoing_text,
    c.last_read_at,
    c.updated_at
FROM hr_conversations AS c
LEFT JOIN hr_messages AS m ON m.conversation_key = c.conversation_key
GROUP BY c.conversation_key
HAVING c.pending_outgoing_text IS NOT NULL OR unread_inbound_count > 0;

CREATE VIEW IF NOT EXISTS vw_operation_summary AS
SELECT
    o.operation_id,
    o.workflow_id,
    o.started_at,
    o.ended_at,
    COUNT(DISTINCT wd.id) AS decisions_made,
    COUNT(DISTINCT CASE WHEN wd.action_taken = 1 THEN wd.id END) AS actions_executed,
    COUNT(DISTINCT tr.id) AS trace_entries,
    o.final_status,
    o.error_detail
FROM operation_records AS o
LEFT JOIN workflow_decisions AS wd ON wd.operation_id = o.operation_id
LEFT JOIN trace_records AS tr ON tr.operation_id = o.operation_id
GROUP BY o.operation_id;
