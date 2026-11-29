-- AgentFlow Studio 表结构（按可迁移设计，不用 SQLite 专有语法）
-- 多租户：所有业务表都带 owner_id（users.id）；内置资源使用 owner_id='system'
-- 资源名唯一改为 (owner_id, name)，不同用户可以使用同名工具 / MCP / 知识库

CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    phone TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_users_phone ON users(phone);

CREATE TABLE IF NOT EXISTS user_sessions (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    token_hash TEXT NOT NULL UNIQUE,
    expires_at TEXT NOT NULL,
    created_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    revoked_at TEXT,
    user_agent TEXT,
    ip TEXT,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_sessions_user ON user_sessions(user_id, expires_at);

CREATE TABLE IF NOT EXISTS flows (
    id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL,
    name TEXT NOT NULL,
    -- version = 发布指针：回滚会把它指回历史版本，发布永远按 MAX(version)+1 追加
    version INTEGER NOT NULL DEFAULT 1,
    -- 冗余缓存：草稿指纹 / 发布指纹，列表页判断「是否有未发布改动」
    draft_hash TEXT,
    published_hash TEXT,
    dsl_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_flows_owner ON flows(owner_id, updated_at DESC);

CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL,
    -- v2：flow | agent；target_id 分别对应 flows.id / agents.id
    target_type TEXT NOT NULL DEFAULT 'flow',
    target_id TEXT NOT NULL,
    -- 运行实际对应的发布版本（agent 运行也填），0 表示从未发布
    target_version INTEGER NOT NULL DEFAULT 0,
    -- published = 当前保存内容与发布指针一致；draft = 跑的是未发布改动
    version_mode TEXT NOT NULL DEFAULT 'published',
    -- 运行期版本清单：配置指纹 / Agent 版本 / 工具指纹 / 代码 commit
    manifest_json TEXT,
    status TEXT NOT NULL,
    inputs_json TEXT NOT NULL,
    outputs_json TEXT,
    state_json TEXT NOT NULL DEFAULT '{}',
    error TEXT,
    token_usage INTEGER NOT NULL DEFAULT 0,
    cost REAL NOT NULL DEFAULT 0.0,
    started_at TEXT,
    finished_at TEXT,
    conversation_id TEXT
);

CREATE INDEX IF NOT EXISTS idx_runs_owner ON runs(owner_id, started_at DESC);
CREATE INDEX IF NOT EXISTS idx_runs_target ON runs(owner_id, target_type, target_id, started_at);
CREATE INDEX IF NOT EXISTS idx_runs_conv ON runs(owner_id, conversation_id);

CREATE TABLE IF NOT EXISTS run_events (
    run_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    type TEXT NOT NULL,
    node_id TEXT,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (run_id, seq),
    FOREIGN KEY (run_id) REFERENCES runs(id)
);

CREATE TABLE IF NOT EXISTS settings (
    owner_id TEXT NOT NULL,
    key TEXT NOT NULL,
    value_json TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (owner_id, key)
);

CREATE TABLE IF NOT EXISTS tools (
    id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL,
    name TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    -- 整份 ToolDef（含 kind/schema/endpoint/risk/method/headers/body/超时/重试/幂等）都在这里
    definition_json TEXT,
    created_at TEXT,
    updated_at TEXT,
    UNIQUE(owner_id, name)
);

CREATE INDEX IF NOT EXISTS idx_tools_owner ON tools(owner_id, created_at);

CREATE TABLE IF NOT EXISTS tool_invocations (
    id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL,
    tool_id TEXT NOT NULL,
    tool_name TEXT NOT NULL,
    run_id TEXT,
    node_id TEXT,
    args_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    latency_ms INTEGER NOT NULL DEFAULT 0,
    http_status INTEGER,
    result_json TEXT,
    error TEXT,
    idem_key TEXT,
    idem_hit INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_inv_owner ON tool_invocations(owner_id, created_at);
CREATE INDEX IF NOT EXISTS idx_inv_tool ON tool_invocations(owner_id, tool_id, created_at);
CREATE INDEX IF NOT EXISTS idx_inv_idem ON tool_invocations(owner_id, idem_key, created_at);

CREATE TABLE IF NOT EXISTS mcp_servers (
    id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL,
    name TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    -- 整份 MCPServerDef（含 transport/args/env/cwd/timeout）都在这里
    definition_json TEXT,
    created_at TEXT,
    updated_at TEXT,
    UNIQUE(owner_id, name)
);

CREATE INDEX IF NOT EXISTS idx_mcp_owner ON mcp_servers(owner_id, name);

CREATE TABLE IF NOT EXISTS knowledge_bases (
    id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL,
    name TEXT NOT NULL,
    collection TEXT NOT NULL UNIQUE,
    chunk_size INTEGER NOT NULL DEFAULT 400,
    overlap INTEGER NOT NULL DEFAULT 50,
    embedding_model TEXT NOT NULL DEFAULT 'bm25-local',
    doc_count INTEGER NOT NULL DEFAULT 0,
    chunk_count INTEGER NOT NULL DEFAULT 0,
    created_at TEXT,
    updated_at TEXT,
    UNIQUE(owner_id, name)
);

CREATE INDEX IF NOT EXISTS idx_kb_owner ON knowledge_bases(owner_id, created_at);

CREATE TABLE IF NOT EXISTS kb_documents (
    id TEXT PRIMARY KEY,
    kb_id TEXT NOT NULL,
    title TEXT NOT NULL,
    content TEXT NOT NULL,
    chunk_count INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    FOREIGN KEY (kb_id) REFERENCES knowledge_bases(id)
);

CREATE TABLE IF NOT EXISTS kb_chunks (
    id TEXT PRIMARY KEY,
    kb_id TEXT NOT NULL,
    doc_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    text TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (doc_id) REFERENCES kb_documents(id)
);

CREATE INDEX IF NOT EXISTS idx_chunks_kb ON kb_chunks(kb_id);

CREATE TABLE IF NOT EXISTS eval_sets (
    id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL,
    name TEXT NOT NULL,
    cases_json TEXT NOT NULL,
    rubric_version TEXT NOT NULL DEFAULT 'v1',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_eval_owner ON eval_sets(owner_id, created_at);

-- R6 质量体系：单次 run 的评测快照；允许重复评测，查询取最新
CREATE TABLE IF NOT EXISTS eval_results (
    id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    target_type TEXT NOT NULL,
    target_id TEXT NOT NULL,
    target_version INTEGER NOT NULL DEFAULT 0,
    version_mode TEXT NOT NULL DEFAULT 'published',
    config_hash TEXT NOT NULL DEFAULT '',
    code_commit TEXT,
    rubric_version TEXT NOT NULL DEFAULT 'v1.0',
    overall_score REAL NOT NULL DEFAULT 0,
    grade TEXT NOT NULL DEFAULT 'F',
    passed INTEGER NOT NULL DEFAULT 0,
    hard_failures_json TEXT NOT NULL DEFAULT '[]',
    metrics_json TEXT NOT NULL DEFAULT '[]',
    groups_json TEXT NOT NULL DEFAULT '{}',
    attribution_json TEXT NOT NULL DEFAULT '{}',
    trace_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_eval_results_run
    ON eval_results(owner_id, run_id);
CREATE INDEX IF NOT EXISTS idx_eval_results_target
    ON eval_results(owner_id, target_type, target_id, created_at DESC);

-- R5.1 对话模式：一个会话绑定一个流程；助手回复不单独落表，按 run_id 从 runs 还原
CREATE TABLE IF NOT EXISTS conversations (
    id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL,
    agent_id TEXT NOT NULL,
    flow_id TEXT,
    node_id TEXT,
    title TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_conversations_owner
    ON conversations(owner_id, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_conversations_scope
    ON conversations(owner_id, agent_id, flow_id, node_id, updated_at DESC);

CREATE TABLE IF NOT EXISTS chat_turns (
    id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL,
    user_content TEXT NOT NULL,
    run_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (conversation_id) REFERENCES conversations(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_chat_turns_conv ON chat_turns(conversation_id, created_at);

-- 运行中追加的对话：先排队，当前 run 结束后由服务端自动串行派发
CREATE TABLE IF NOT EXISTS chat_queue (
    id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL,
    owner_id TEXT NOT NULL,
    content TEXT NOT NULL,
    variables_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'pending', -- pending | dispatched | cancelled | failed
    run_id TEXT,
    error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (conversation_id) REFERENCES conversations(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_chat_queue_conv
    ON chat_queue(owner_id, conversation_id, status, created_at);


-- v2：Agent 是用户私有资源，整份定义（变量/提示词/资源/模型/输出）存 JSON
CREATE TABLE IF NOT EXISTS agents (
    id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    definition_json TEXT NOT NULL,
    -- published_version 是发布指针；0 表示还没发布过
    published_version INTEGER NOT NULL DEFAULT 0,
    draft_hash TEXT,
    published_hash TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_agents_owner ON agents(owner_id, updated_at DESC);

-- Agent 文档资源：用户上传的 PDF / Word / Markdown，抽取文本后供 @file[别名] 注入
CREATE TABLE IF NOT EXISTS agent_files (
    id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL,
    filename TEXT NOT NULL,
    extension TEXT NOT NULL,
    size_bytes INTEGER NOT NULL DEFAULT 0,
    text_content TEXT NOT NULL,
    text_chars INTEGER NOT NULL DEFAULT 0,
    truncated INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_agent_files_owner
    ON agent_files(owner_id, created_at DESC);

-- Skill 资源：content 为 SKILL.md 正文，files_json 保存完整 Skill 文件夹（含附件）；is_public=1 对其他账号只读
CREATE TABLE IF NOT EXISTS skills (
    id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    content TEXT NOT NULL,
    files_json TEXT NOT NULL DEFAULT '[]',
    is_public INTEGER NOT NULL DEFAULT 1,
    source_filename TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_skills_owner
    ON skills(owner_id, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_skills_public
    ON skills(is_public, updated_at DESC);

-- R6.0 版本层：只追加、不可变；草稿层被覆盖不影响这里的快照
CREATE TABLE IF NOT EXISTS agent_versions (
    id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL,
    agent_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    config_hash TEXT NOT NULL,
    bundle_hash TEXT NOT NULL,
    snapshot_json TEXT NOT NULL,
    manifest_json TEXT NOT NULL,
    code_commit TEXT,
    name TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    restored_from INTEGER,
    created_at TEXT NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_agent_versions
    ON agent_versions(owner_id, agent_id, version);
CREATE INDEX IF NOT EXISTS idx_agent_versions_owner
    ON agent_versions(owner_id, agent_id, version DESC);

CREATE TABLE IF NOT EXISTS flow_versions (
    id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL,
    flow_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    config_hash TEXT NOT NULL,
    bundle_hash TEXT NOT NULL,
    snapshot_json TEXT NOT NULL,
    manifest_json TEXT NOT NULL,
    code_commit TEXT,
    name TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    restored_from INTEGER,
    created_at TEXT NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_flow_versions
    ON flow_versions(owner_id, flow_id, version);
CREATE INDEX IF NOT EXISTS idx_flow_versions_owner
    ON flow_versions(owner_id, flow_id, version DESC);
