-- Personal Agent Phase 1+2 PostgreSQL 16 + pgvector schema
CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS pa_user (
    id              BIGINT PRIMARY KEY,
    phone_hash      VARCHAR(64) UNIQUE,
    nickname        VARCHAR(64) NOT NULL,
    avatar_url      VARCHAR(512) DEFAULT '',
    timezone        VARCHAR(32) NOT NULL DEFAULT 'Asia/Shanghai',
    role            VARCHAR(16) NOT NULL DEFAULT 'user',
    status          SMALLINT NOT NULL DEFAULT 1,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS pa_user_device (
    id              BIGINT PRIMARY KEY,
    user_id         BIGINT NOT NULL REFERENCES pa_user(id) ON DELETE CASCADE,
    push_cid        VARCHAR(128) NOT NULL UNIQUE,
    platform        VARCHAR(16) NOT NULL,
    app_version     VARCHAR(32) DEFAULT '',
    is_active       BOOLEAN NOT NULL DEFAULT TRUE,
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_pa_device_user ON pa_user_device(user_id, is_active);

CREATE TABLE IF NOT EXISTS pa_external_connection (
    id                  BIGINT PRIMARY KEY,
    user_id             BIGINT NOT NULL REFERENCES pa_user(id) ON DELETE CASCADE,
    provider            VARCHAR(32) NOT NULL,
    external_user_id    VARCHAR(128) NOT NULL,
    scopes_json         JSONB NOT NULL DEFAULT '[]'::jsonb,
    access_token_enc    TEXT NOT NULL,
    refresh_token_enc   TEXT,
    token_expires_at    TIMESTAMPTZ,
    status              VARCHAR(16) NOT NULL DEFAULT 'ACTIVE',
    last_synced_at      TIMESTAMPTZ,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (user_id, provider)
);

CREATE TABLE IF NOT EXISTS pa_conversation (
    id              BIGINT PRIMARY KEY,
    user_id         BIGINT NOT NULL REFERENCES pa_user(id) ON DELETE CASCADE,
    title           VARCHAR(128) NOT NULL DEFAULT '私人总管',
    thread_id       VARCHAR(64) NOT NULL UNIQUE,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_pa_conv_user ON pa_conversation(user_id, updated_at DESC);

CREATE TABLE IF NOT EXISTS pa_message (
    id              BIGINT PRIMARY KEY,
    conversation_id BIGINT NOT NULL REFERENCES pa_conversation(id) ON DELETE CASCADE,
    user_id         BIGINT NOT NULL,
    role            VARCHAR(16) NOT NULL,
    agent_id        VARCHAR(32),
    content         TEXT NOT NULL DEFAULT '',
    cards_json      JSONB NOT NULL DEFAULT '[]'::jsonb,
    trace_id        VARCHAR(64),
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_pa_msg_conv ON pa_message(conversation_id, created_at DESC);

CREATE TABLE IF NOT EXISTS pa_task_blackboard (
    id              BIGINT PRIMARY KEY,
    user_id         BIGINT NOT NULL,
    conversation_id BIGINT NOT NULL,
    root_goal       TEXT NOT NULL,
    state_json      JSONB NOT NULL,
    status          VARCHAR(16) NOT NULL DEFAULT 'RUNNING',
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_pa_board_user ON pa_task_blackboard(user_id, status, updated_at DESC);

CREATE TABLE IF NOT EXISTS pa_entity_wiki (
    id              BIGINT PRIMARY KEY,
    user_id         BIGINT NOT NULL,
    entity_type     VARCHAR(32) NOT NULL,
    entity_key      VARCHAR(128) NOT NULL,
    title           VARCHAR(128) NOT NULL,
    summary_md      TEXT NOT NULL,
    facts_json      JSONB NOT NULL DEFAULT '{}'::jsonb,
    embedding_json  JSONB,
    embedding       vector(1024),
    version         INT NOT NULL DEFAULT 1,
    source_tags     JSONB NOT NULL DEFAULT '[]'::jsonb,
    linked_keys     JSONB NOT NULL DEFAULT '[]'::jsonb,
    importance      DOUBLE PRECISION NOT NULL DEFAULT 0.7,
    access_count    INT NOT NULL DEFAULT 0,
    last_accessed_at TIMESTAMPTZ,
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (user_id, entity_type, entity_key)
);
CREATE INDEX IF NOT EXISTS idx_pa_wiki_user_type ON pa_entity_wiki(user_id, entity_type);
CREATE INDEX IF NOT EXISTS idx_pa_wiki_user_ver_upd ON pa_entity_wiki(user_id, updated_at, version);
CREATE INDEX IF NOT EXISTS idx_pa_wiki_embedding_hnsw ON pa_entity_wiki USING hnsw (embedding vector_cosine_ops) WITH (m = 16, ef_construction = 64);

CREATE TABLE IF NOT EXISTS pa_user_wiki_meta (
    user_id         BIGINT PRIMARY KEY,
    revision        BIGINT NOT NULL DEFAULT 1,
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS pa_approval_request (
    id              BIGINT PRIMARY KEY,
    user_id         BIGINT NOT NULL,
    thread_id       VARCHAR(64) NOT NULL,
    agent_id        VARCHAR(32) NOT NULL,
    tool_name       VARCHAR(64) NOT NULL,
    risk_level      VARCHAR(8) NOT NULL,
    action_summary  VARCHAR(512) NOT NULL,
    payload_json    JSONB NOT NULL,
    status          VARCHAR(16) NOT NULL DEFAULT 'PENDING',
    expires_at      TIMESTAMPTZ NOT NULL,
    decided_at      TIMESTAMPTZ,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_pa_approval_user ON pa_approval_request(user_id, status, expires_at);

CREATE TABLE IF NOT EXISTS pa_proactive_reminder (
    id              BIGINT PRIMARY KEY,
    user_id         BIGINT NOT NULL,
    category        VARCHAR(32) NOT NULL,
    dedup_key       VARCHAR(128) NOT NULL,
    priority        SMALLINT NOT NULL DEFAULT 2,
    trigger_at      TIMESTAMPTZ NOT NULL,
    title           VARCHAR(128) NOT NULL,
    payload_json    JSONB NOT NULL,
    status          VARCHAR(16) NOT NULL DEFAULT 'PENDING',
    sent_at         TIMESTAMPTZ,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (user_id, dedup_key)
);
CREATE INDEX IF NOT EXISTS idx_pa_reminder_scan ON pa_proactive_reminder(status, trigger_at);

CREATE TABLE IF NOT EXISTS pa_trip_itinerary (
    id              BIGINT PRIMARY KEY,
    user_id         BIGINT NOT NULL,
    trip_type       VARCHAR(16) NOT NULL DEFAULT 'TRAIN_12306',
    train_no        VARCHAR(16) NOT NULL,
    depart_station  VARCHAR(64) NOT NULL,
    arrive_station  VARCHAR(64) NOT NULL,
    depart_time     TIMESTAMPTZ NOT NULL,
    arrive_time     TIMESTAMPTZ,
    seat_info       VARCHAR(64) DEFAULT '',
    ticket_gate     VARCHAR(32) DEFAULT '',
    linked_entity   VARCHAR(128),
    source          VARCHAR(16) NOT NULL DEFAULT 'TEXT_PARSE',
    status          VARCHAR(16) NOT NULL DEFAULT 'UPCOMING',
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_pa_trip_user_time ON pa_trip_itinerary(user_id, depart_time);

CREATE TABLE IF NOT EXISTS pa_user_policy (
    user_id         BIGINT PRIMARY KEY REFERENCES pa_user(id) ON DELETE CASCADE,
    quiet_start     VARCHAR(8) NOT NULL DEFAULT '22:30',
    quiet_end       VARCHAR(8) NOT NULL DEFAULT '07:30',
    daily_push_cap  SMALLINT NOT NULL DEFAULT 3,
    policy_json              JSONB NOT NULL DEFAULT '{"train_lead_minutes":120,"viewing_lead_minutes":120,"rent_pay_lead_days":3,"weather_mode":"alert_only","muted_categories":[]}'::jsonb,
    last_refined_at          TIMESTAMPTZ,
    last_consolidated_msg_id BIGINT,
    updated_at               TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS pa_proactive_feedback (
    id              BIGINT PRIMARY KEY,
    user_id         BIGINT NOT NULL,
    reminder_id     BIGINT NOT NULL,
    category        VARCHAR(32) NOT NULL,
    feedback_type   VARCHAR(24) NOT NULL,
    note            VARCHAR(255) DEFAULT '',
    processed       BOOLEAN NOT NULL DEFAULT FALSE,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_pa_fb_nightly ON pa_proactive_feedback(processed, user_id, created_at);

CREATE TABLE IF NOT EXISTS pa_webhook_event_log (
    event_id        VARCHAR(64) PRIMARY KEY,
    provider        VARCHAR(32) NOT NULL,
    event_type      VARCHAR(48) NOT NULL,
    payload_hash    CHAR(64) NOT NULL,
    status          VARCHAR(16) NOT NULL DEFAULT 'RECEIVED',
    received_at     TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS pa_sentinel_audit (
    id              BIGINT PRIMARY KEY,
    user_id         BIGINT NOT NULL,
    agent_id        VARCHAR(32) NOT NULL,
    action_name     VARCHAR(64) NOT NULL,
    risk_level      VARCHAR(16) NOT NULL,
    decision        VARCHAR(24) NOT NULL,
    reason          VARCHAR(512) DEFAULT '',
    target_summary  VARCHAR(512) DEFAULT '',
    trace_id        VARCHAR(64),
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_pa_sentinel_user_time ON pa_sentinel_audit(user_id, created_at DESC);

CREATE TABLE IF NOT EXISTS pa_mcp_server_config (
    id                 BIGINT PRIMARY KEY,
    owner_user_id      BIGINT NOT NULL DEFAULT 0,
    name               VARCHAR(64) NOT NULL,
    display_name       VARCHAR(128) NOT NULL DEFAULT '',
    transport          VARCHAR(24) NOT NULL DEFAULT 'streamable_http',
    command            VARCHAR(256) NOT NULL DEFAULT '',
    args_json          JSONB NOT NULL DEFAULT '[]'::jsonb,
    url                VARCHAR(512) NOT NULL DEFAULT '',
    headers_enc        TEXT,
    env_enc            TEXT,
    target_agents_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    default_risk_level VARCHAR(8) NOT NULL DEFAULT 'L3',
    timeout_seconds    DOUBLE PRECISION NOT NULL DEFAULT 20.0,
    is_enabled         BOOLEAN NOT NULL DEFAULT TRUE,
    is_builtin         BOOLEAN NOT NULL DEFAULT FALSE,
    revision           INT NOT NULL DEFAULT 1,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at         TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (owner_user_id, name)
);
CREATE INDEX IF NOT EXISTS idx_pa_mcp_srv_owner_enabled ON pa_mcp_server_config(owner_user_id, is_enabled, updated_at DESC);

CREATE TABLE IF NOT EXISTS pa_mcp_tool_policy (
    id                 BIGINT PRIMARY KEY,
    owner_user_id      BIGINT NOT NULL DEFAULT 0,
    server_name        VARCHAR(64) NOT NULL,
    tool_name          VARCHAR(128) NOT NULL,
    risk_level         VARCHAR(8) NOT NULL DEFAULT 'L3',
    is_manually_graded BOOLEAN NOT NULL DEFAULT FALSE,
    is_enabled         BOOLEAN NOT NULL DEFAULT TRUE,
    description        TEXT NOT NULL DEFAULT '',
    input_schema_json  JSONB NOT NULL DEFAULT '{}'::jsonb,
    updated_at         TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (owner_user_id, server_name, tool_name)
);
CREATE INDEX IF NOT EXISTS idx_pa_mcp_tool_owner_server ON pa_mcp_tool_policy(owner_user_id, server_name, is_enabled);
