# 02. 核心领域模型与数据库设计

## 1. 设计原则与引擎约定

- **默认引擎**：SQLite 3.40+，连接初始化必须执行以下 PRAGMA：
  ```sql
  PRAGMA journal_mode = WAL;
  PRAGMA synchronous = NORMAL;
  PRAGMA busy_timeout = 5000;
  PRAGMA foreign_keys = ON;
  PRAGMA temp_store = MEMORY;
  PRAGMA cache_size = -16000; -- 约 16MB 页缓存，兼顾低配主机性能
  ```
- **PostgreSQL 迁移兼容性规范**：
  1. 所有表由 **SQLAlchemy 2.0 Declarative + Alembic** 统一管理；禁止使用 SQLite 独有语法（如 `WITHOUT ROWID`、`AUTOINCREMENT` 隐式依赖）。
  2. 主键优先使用 **ULID（26 位按时间有序的字符串 `VARCHAR(26)`）** 或标准 `BIGINT`（流水日志表使用 `INTEGER PRIMARY KEY`）。使用 ULID 可保证离线生成、天然按时间排序且跨 SQLite/PG 完全一致。
  3. JSON 字段统一使用 SQLAlchemy `JSON` 类型（SQLite 存 `TEXT`，PG 存 `JSONB`）。
  4. 时间字段统一存储 **UTC ISO-8601 字符串**（`YYYY-MM-DDTHH:MM:SS.ffffffZ`）或 SQLAlchemy `DateTime(timezone=True)`，业务逻辑层统一使用 `datetime.now(timezone.utc)`。

---

## 2. 全局枚举契约（全栈统一常量）

以下枚举在数据库字段、Python Pydantic、OpenAPI、Vue TypeScript 及 Muse 执行文档中保持**逐字一致**：

| 枚举名 | 合法值 | 说明 |
| :--- | :--- | :--- |
| `Platform` | `wechat_linux`, `dingtalk`, `chaoxing`, `email`, `custom_webhook` | 消息来源平台标识 |
| `IngestMode` | `push`, `pull` | 采集模式（实时推送 / 定时轮询） |
| `AdapterHealthStatus` | `online`, `waiting_qr_login`, `key_extracting`, `degraded`, `offline` | 采集器健康状态 |
| `MessageType` | `text`, `announcement`, `image`, `card`, `file`, `voice`, `video`, `system`, `recalled`, `unknown` | 归一化消息类型 |
| `RawMessageProcessStatus` | `received`, `filtered_out`, `queued_batch`, `processed`, `failed`, `purged` | 原始消息处理状态 |
| `BatchStatus` | `accumulating`, `processing`, `completed`, `failed`, `skipped` | 滑动窗口聚合批次状态 |
| `TodoStatus` | `pending_confirm`, `todo`, `in_progress`, `done`, `ignored`, `cancelled` | 待办生命周期状态 |
| `TodoPriority` | `urgent`, `high`, `medium`, `low` | 优先级 |
| `DuePrecision` | `exact_minute`, `exact_date`, `fuzzy`, `none` | 截止时间精确度 |
| `NotifyEventType` | `daily_digest_morning`, `daily_digest_evening`, `urgent_todo_created`, `todo_updated`, `ddl_countdown`, `adapter_offline`, `adapter_recovered`, `system_alert` | 推送事件类型 |
| `NotifyChannel` | `muse_ilink`, `smtp`, `webhook` | 下行推送通道 |

---

## 3. 实体关系图（ER Diagram）

```mermaid
erDiagram
    platform_adapters ||--o{ monitored_channels : "owns"
    platform_adapters ||--o{ adapter_health_events : "emits"
    monitored_channels ||--o{ raw_messages : "receives"
    monitored_channels ||--o{ message_batches : "aggregates"
    message_batches ||--o{ raw_messages : "contains"
    message_batches ||--o{ llm_call_logs : "triggers"
    todos ||--o{ todo_sources : "backed_by"
    raw_messages ||--o{ todo_sources : "evidences"
    todos ||--o{ todo_revisions : "audits"
    todos ||--o{ notification_logs : "reminds"

    platform_adapters {
        string id PK
        string platform UK
        string ingest_mode
        string health_status
        datetime last_heartbeat_at
    }
    monitored_channels {
        string id PK
        string platform
        string external_channel_id
        string display_name
        boolean is_enabled
        json filter_rules
    }
    raw_messages {
        string id PK
        string platform
        string external_msg_id
        string channel_id FK
        string batch_id FK
        string msg_type
        string process_status
        datetime expires_at
    }
    message_batches {
        string id PK
        string channel_id FK
        string status
        datetime window_expires_at
        text merged_content
    }
    todos {
        string id PK
        string title
        datetime due_at
        string due_precision
        string priority
        string status
        float confidence
        string semantic_fingerprint
        integer version
    }
    todo_sources {
        string id PK
        string todo_id FK
        string raw_message_id FK
        string source_role
        text excerpt_snapshot
    }
    todo_revisions {
        string id PK
        string todo_id FK
        string actor
        string trigger_msg_id
        json diff_json
    }
```

---

## 4. 完整表结构 DDL（SQLite WAL 基准）

### 4.1 `platform_adapters` — 平台采集器注册与心跳表
管理所有已注册和预留的外部平台适配器状态。

```sql
CREATE TABLE platform_adapters (
    id                  VARCHAR(26) PRIMARY KEY,
    platform            VARCHAR(32) NOT NULL UNIQUE,   -- wechat_linux | dingtalk | chaoxing ...
    display_name        VARCHAR(64) NOT NULL,
    ingest_mode         VARCHAR(16) NOT NULL,          -- push | pull
    endpoint_url        VARCHAR(255),                  -- Sidecar 控制/健康检查地址，如 http://noticer-wechat-bridge:8090
    token_hash          VARCHAR(128) NOT NULL,         -- 校验 Sidecar 上报的 Bearer Token SHA-256 哈希
    is_enabled          BOOLEAN NOT NULL DEFAULT 1,
    health_status       VARCHAR(32) NOT NULL DEFAULT 'offline',
    status_detail       TEXT,                          -- 最近状态说明，如 "等待微信扫码登录" / "WAL 正常"
    cursor_state_json   TEXT NOT NULL DEFAULT '{}',    -- 平台拉取/增量游标快照（Pull 模式由 Core 维护，Push 模式镜像记录）
    config_json         TEXT NOT NULL DEFAULT '{}',    -- 平台专有配置（如轮询间隔、超时）
    last_heartbeat_at   DATETIME,
    last_message_at     DATETIME,
    created_at          DATETIME NOT NULL,
    updated_at          DATETIME NOT NULL
);
```

### 4.2 `monitored_channels` — 会话白名单与精细过滤规则表
对应微信群聊/私聊/公众号，或未来钉钉群、学习通课程。

```sql
CREATE TABLE monitored_channels (
    id                  VARCHAR(26) PRIMARY KEY,
    platform            VARCHAR(32) NOT NULL,
    external_channel_id VARCHAR(128) NOT NULL,         -- 如微信 chatroom wxid_xxx@chatroom 或 wxid_xxx
    channel_type        VARCHAR(32) NOT NULL,          -- group | direct | official_account | course
    display_name        VARCHAR(128) NOT NULL,         -- 群名或联系人备注名
    alias_name          VARCHAR(128),                  -- 用户自定义简称，如“高数课程群”
    is_enabled          BOOLEAN NOT NULL DEFAULT 0,    -- 是否加入监听白名单（默认同步发现为 0，用户勾选开启）
    filter_mode         VARCHAR(32) NOT NULL DEFAULT 'all', -- all | rule_match
    filter_rules_json   TEXT NOT NULL DEFAULT '{}',    -- 见下方 JSON Schema
    window_seconds      INTEGER NOT NULL DEFAULT 75,   -- 本会话专属滑动聚合窗口（秒），默认 75s
    default_category    VARCHAR(64),                   -- 默认待办分类标签，如“课程作业/实验室/社团”
    member_count        INTEGER,
    last_synced_at      DATETIME,
    created_at          DATETIME NOT NULL,
    updated_at          DATETIME NOT NULL,
    UNIQUE (platform, external_channel_id)
);

CREATE INDEX idx_channels_platform_enabled ON monitored_channels (platform, is_enabled);
```

**`filter_rules_json` 标准结构**：
```json
{
  "allow_senders": ["wxid_teacher_01", "班长张三"],
  "block_senders": ["wxid_bot_spam"],
  "always_pass_announcement": true,
  "always_pass_at_all": true,
  "always_pass_at_me": true,
  "include_keywords": ["截止", "DDL", "提交", "通知", "作业", "报名", "答辩", "开会"],
  "include_regexes": ["\\d{1,2}[月/.-]\\d{1,2}[日号]?.*(前|截止)"],
  "exclude_keywords": ["收到", "谢谢老师", "辛苦了", "哈哈哈", "红包"],
  "enable_image_vision": true,
  "min_text_length": 4
}
```

### 4.3 `raw_messages` — 归一化原始消息表（30 天 TTL）
记录所有进入 Noticer 的标准化消息，保证全局幂等、聚合溯源与到期清理。

```sql
CREATE TABLE raw_messages (
    id                  VARCHAR(26) PRIMARY KEY,
    platform            VARCHAR(32) NOT NULL,
    external_msg_id     VARCHAR(128) NOT NULL,         -- 平台原生消息 ID（微信 MsgSvrID / LocalId 组合）
    channel_id          VARCHAR(26) NOT NULL REFERENCES monitored_channels(id) ON DELETE CASCADE,
    batch_id            VARCHAR(26) REFERENCES message_batches(id) ON DELETE SET NULL,
    sender_external_id  VARCHAR(128) NOT NULL,
    sender_name         VARCHAR(128) NOT NULL,
    msg_type            VARCHAR(32) NOT NULL,          -- text | announcement | image | card | file | voice ...
    content_text        TEXT,                          -- 纯文本正文（到期 TTL 清理时可置 NULL）
    vision_text         TEXT,                          -- 图片经 VLM/OCR 提取的文字
    quote_msg_ext_id    VARCHAR(128),                  -- 被引用消息的外部 ID
    quote_excerpt       TEXT,                          -- 被引用消息摘要
    card_title          VARCHAR(255),                  -- 小程序/链接卡片标题
    card_description    TEXT,                          -- 卡片描述
    card_url            TEXT,                          -- 卡片链接（如腾讯文档/问卷星 URL）
    media_local_path    VARCHAR(512),                  -- 本地缓存图片路径（TTL 清理时物理删除）
    media_meta_json     TEXT NOT NULL DEFAULT '{}',    -- 文件名、大小、语音时长等元信息
    is_at_all           BOOLEAN NOT NULL DEFAULT 0,
    is_at_me            BOOLEAN NOT NULL DEFAULT 0,
    is_announcement     BOOLEAN NOT NULL DEFAULT 0,
    process_status      VARCHAR(32) NOT NULL DEFAULT 'received',
    filter_reason       VARCHAR(128),                  -- 命中或过滤原因，如 "rule:at_all" / "filtered:noise_keyword"
    sent_at             DATETIME NOT NULL,             -- 消息在源平台的实际发送时间（UTC）
    received_at         DATETIME NOT NULL,             -- Noticer 收到时间（UTC）
    expires_at          DATETIME NOT NULL,             -- 默认 received_at + 30 天
    UNIQUE (platform, external_msg_id)
);

CREATE INDEX idx_raw_messages_channel_sent ON raw_messages (channel_id, sent_at DESC);
CREATE INDEX idx_raw_messages_batch ON raw_messages (batch_id);
CREATE INDEX idx_raw_messages_expires ON raw_messages (expires_at) WHERE process_status != 'purged';
```

### 4.4 `message_batches` — 滑动时间窗聚合批次表
将同一会话短时间内的连发消息聚合成一个推理单元。

```sql
CREATE TABLE message_batches (
    id                  VARCHAR(26) PRIMARY KEY,
    channel_id          VARCHAR(26) NOT NULL REFERENCES monitored_channels(id) ON DELETE CASCADE,
    group_key           VARCHAR(160) NOT NULL,         -- 聚合键：channel_id 或 channel_id:sender_id
    status              VARCHAR(32) NOT NULL DEFAULT 'accumulating',
    message_count       INTEGER NOT NULL DEFAULT 0,
    window_started_at   DATETIME NOT NULL,
    window_expires_at   DATETIME NOT NULL,             -- 静默截止时间，到期触发推理
    window_hard_cap_at  DATETIME NOT NULL,             -- 最长等待上限（started_at + 180s）
    merged_prompt_text  TEXT,                          -- 组装并脱敏后的完整输入文本（受 TTL 清理）
    ai_decision_json    TEXT,                          -- LLM 返回的原始结构化 JSON
    retry_count         INTEGER NOT NULL DEFAULT 0,
    last_error          TEXT,
    processed_at        DATETIME,
    created_at          DATETIME NOT NULL,
    updated_at          DATETIME NOT NULL
);

CREATE INDEX idx_batches_status_expires ON message_batches (status, window_expires_at);
```

### 4.5 `todos` — 核心结构化待办表（永久保留）

```sql
CREATE TABLE todos (
    id                      VARCHAR(26) PRIMARY KEY,
    title                   VARCHAR(200) NOT NULL,     -- 简洁明确的任务标题（10~40字）
    description             TEXT NOT NULL DEFAULT '',  -- 具体要求、地点、提交方式、材料清单
    category                VARCHAR(64) NOT NULL DEFAULT '未分类',
    tags_json               TEXT NOT NULL DEFAULT '[]',-- 标签数组，如 ["课程作业", "需盖章"]
    due_at                  DATETIME,                  -- 换算后的精确/推定截止时间（UTC）
    due_precision           VARCHAR(16) NOT NULL DEFAULT 'none', -- exact_minute | exact_date | fuzzy | none
    due_raw_text            VARCHAR(128),              -- 原文时间表述，如 "本周五晚8点前"
    priority                VARCHAR(16) NOT NULL DEFAULT 'medium', -- urgent | high | medium | low
    status                  VARCHAR(32) NOT NULL DEFAULT 'todo',   -- pending_confirm | todo | in_progress | done | ignored | cancelled
    confidence              REAL NOT NULL DEFAULT 1.0, -- AI 提取置信度 0.0~1.0（手动创建为 1.0）
    ai_reasoning            TEXT,                      -- AI 简短判定理由（方便收件箱人工快速审核）
    action_url              TEXT,                      -- 提取的问卷星/腾讯文档/提交入口链接
    requires_manual_check   BOOLEAN NOT NULL DEFAULT 0,-- 是否含未解析附件/语音需人工点开微信查看
    manual_check_reason     VARCHAR(255),              -- 如 "包含 PDF 附件《实验报告模板.pdf》，请回微信原群下载"
    semantic_fingerprint    VARCHAR(128),              -- 归一化标题+时间桶摘要，辅助去重
    primary_platform        VARCHAR(32) NOT NULL DEFAULT 'wechat_linux',
    primary_channel_name    VARCHAR(128) NOT NULL DEFAULT '',
    source_count            INTEGER NOT NULL DEFAULT 1,-- 关联的原始通知条数（跨群合并时递增）
    version                 INTEGER NOT NULL DEFAULT 1,-- 乐观锁版本号
    completed_at            DATETIME,
    created_at              DATETIME NOT NULL,
    updated_at              DATETIME NOT NULL
);

CREATE INDEX idx_todos_status_due ON todos (status, due_at ASC);
CREATE INDEX idx_todos_priority_status ON todos (priority, status);
CREATE INDEX idx_todos_updated ON todos (updated_at DESC);
```

### 4.6 `todo_sources` — 待办与原始消息溯源关联表（支持跨群多源合并 + 过期快照）
即使 30 天后 `raw_messages` 正文被清理，本表保留的 `excerpt_snapshot` 仍可支撑待办来源回溯。

```sql
CREATE TABLE todo_sources (
    id                  VARCHAR(26) PRIMARY KEY,
    todo_id             VARCHAR(26) NOT NULL REFERENCES todos(id) ON DELETE CASCADE,
    raw_message_id      VARCHAR(26) REFERENCES raw_messages(id) ON DELETE SET NULL,
    platform            VARCHAR(32) NOT NULL,
    channel_name        VARCHAR(128) NOT NULL,
    sender_name         VARCHAR(128) NOT NULL,
    source_role         VARCHAR(32) NOT NULL DEFAULT 'origin', -- origin | duplicate_source | update_source
    excerpt_snapshot    VARCHAR(400) NOT NULL,         -- 截断保留的关键原文摘要（永久保留）
    sent_at             DATETIME NOT NULL,
    created_at          DATETIME NOT NULL,
    UNIQUE (todo_id, raw_message_id)
);

CREATE INDEX idx_todo_sources_todo ON todo_sources (todo_id, sent_at ASC);
```

### 4.7 `todo_revisions` — 待办变更与改期审计日志表

```sql
CREATE TABLE todo_revisions (
    id                  VARCHAR(26) PRIMARY KEY,
    todo_id             VARCHAR(26) NOT NULL REFERENCES todos(id) ON DELETE CASCADE,
    actor               VARCHAR(32) NOT NULL,          -- ai | user_web | muse_agent | system
    action              VARCHAR(32) NOT NULL,          -- created | updated | status_changed | ddl_changed | merged_source
    trigger_msg_id      VARCHAR(26) REFERENCES raw_messages(id) ON DELETE SET NULL,
    summary             VARCHAR(255) NOT NULL,         -- 人类可读变更说明，如 "截止时间由 12-04 20:00 延后至 12-06 20:00"
    diff_json           TEXT NOT NULL DEFAULT '{}',    -- {"due_at": {"old": "...", "new": "..."}}
    created_at          DATETIME NOT NULL
);

CREATE INDEX idx_revisions_todo ON todo_revisions (todo_id, created_at DESC);
```

### 4.8 `notification_rules` & `notification_logs` — 推送调度配置与防重投日志表

```sql
CREATE TABLE notification_rules (
    id                      VARCHAR(26) PRIMARY KEY,
    morning_digest_cron     VARCHAR(64) NOT NULL DEFAULT '30 8 * * *',
    evening_digest_cron     VARCHAR(64) NOT NULL DEFAULT '0 21 * * *',
    urgent_ddl_hours        INTEGER NOT NULL DEFAULT 24,       -- 新待办 DDL 在 N 小时内触发即时推送
    countdown_hours_json    TEXT NOT NULL DEFAULT '[24, 2]',   -- 临期倒计时提前提醒节点（小时）
    quiet_hours_start       VARCHAR(8) DEFAULT '23:30',        -- 静默免打扰开始（仅免打扰普通提醒，不屏蔽严重掉线告警）
    quiet_hours_end         VARCHAR(8) DEFAULT '07:30',
    digest_include_inbox    BOOLEAN NOT NULL DEFAULT 1,        -- 日报是否附带待确认收件箱数量与摘要
    primary_channel         VARCHAR(32) NOT NULL DEFAULT 'muse_ilink',
    fallback_channel        VARCHAR(32) DEFAULT 'smtp',
    updated_at              DATETIME NOT NULL
);

CREATE TABLE notification_logs (
    id                  VARCHAR(26) PRIMARY KEY,
    idempotency_key     VARCHAR(160) NOT NULL UNIQUE,  -- 如 "ddl_countdown:<todo_id>:24h" / "digest:2026-12-01:morning"
    event_type          VARCHAR(48) NOT NULL,
    channel             VARCHAR(32) NOT NULL,          -- muse_ilink | smtp | webhook
    todo_id             VARCHAR(26) REFERENCES todos(id) ON DELETE SET NULL,
    title               VARCHAR(200) NOT NULL,
    payload_json        TEXT NOT NULL,
    status              VARCHAR(32) NOT NULL DEFAULT 'pending', -- pending | sent | fallback_sent | failed
    attempt_count       INTEGER NOT NULL DEFAULT 0,
    last_error          TEXT,
    sent_at             DATETIME,
    created_at          DATETIME NOT NULL
);

CREATE INDEX idx_notify_logs_status ON notification_logs (status, created_at DESC);
```

### 4.9 `llm_call_logs` — AI 调用成本与可观测性表

```sql
CREATE TABLE llm_call_logs (
    id                  VARCHAR(26) PRIMARY KEY,
    batch_id            VARCHAR(26) REFERENCES message_batches(id) ON DELETE SET NULL,
    task_type           VARCHAR(32) NOT NULL,          -- extract_todo | vision_ocr | summarize
    provider_name       VARCHAR(64) NOT NULL,
    model_name          VARCHAR(128) NOT NULL,
    prompt_tokens       INTEGER NOT NULL DEFAULT 0,
    completion_tokens   INTEGER NOT NULL DEFAULT 0,
    latency_ms          INTEGER NOT NULL DEFAULT 0,
    status              VARCHAR(16) NOT NULL,          -- success | failed | timeout | parse_error
    error_message       TEXT,
    created_at          DATETIME NOT NULL
);

CREATE INDEX idx_llm_logs_created ON llm_call_logs (created_at DESC);
```

### 4.10 `system_configs`, `auth_users`, `adapter_health_events`

```sql
CREATE TABLE system_configs (
    key                 VARCHAR(128) PRIMARY KEY,
    value_json          TEXT NOT NULL,                 -- 敏感键（如 api_key、smtp_pass、webhook_secret）使用 Fernet 对称加密存密文
    is_secret           BOOLEAN NOT NULL DEFAULT 0,
    description         VARCHAR(255),
    updated_at          DATETIME NOT NULL
);

CREATE TABLE auth_users (
    id                  VARCHAR(26) PRIMARY KEY,
    username            VARCHAR(64) NOT NULL UNIQUE,
    password_hash       VARCHAR(255) NOT NULL,         -- Argon2id 哈希
    token_version       INTEGER NOT NULL DEFAULT 1,    -- 修改密码或主动登出全端时 +1 使旧 JWT 立即失效
    ics_token_hash      VARCHAR(128) NOT NULL,         -- ICS 日历订阅随机 Token 的 SHA-256（支持一键轮换）
    last_login_at       DATETIME,
    created_at          DATETIME NOT NULL,
    updated_at          DATETIME NOT NULL
);

CREATE TABLE adapter_health_events (
    id                  VARCHAR(26) PRIMARY KEY,
    platform            VARCHAR(32) NOT NULL,
    prev_status         VARCHAR(32) NOT NULL,
    new_status          VARCHAR(32) NOT NULL,
    reason              TEXT,
    alert_sent          BOOLEAN NOT NULL DEFAULT 0,
    created_at          DATETIME NOT NULL
);

CREATE INDEX idx_health_events_platform ON adapter_health_events (platform, created_at DESC);
```

---

## 5. 数据留存（TTL）、敏感配置加密与每日热备策略

### 5.1 敏感配置落盘加密
- 环境变量 `NOTICER_MASTER_KEY`（32 字节 Base64 Fernet 密钥，部署时自动生成写入 `.env`，权限 `chmod 600`）用于加密 `system_configs` 中所有 `is_secret=1` 的条目（LLM API Key、SMTP 密码、Muse Webhook Secret 等）。
- 前端 GET 配置接口对敏感字段一律返回掩码（如 `sk-****89ab`），仅当用户传入非掩码新值时覆盖加密存储。

### 5.2 30 天 TTL 自动清理任务（每日 `03:15` 执行）
- 默认 `retention_days = 30`（可在 `system_configs` 调整）。
- 清理步骤（严格事务化）：
  1. 查询 `raw_messages WHERE expires_at < NOW() AND process_status != 'purged'`（分批每次 500 条防锁表）。
  2. 若 `media_local_path` 非空且文件存在，从磁盘删除本地图片缓存文件。
  3. 将该批 `raw_messages` 的 `content_text = NULL`、`vision_text = NULL`、`media_local_path = NULL`、`process_status = 'purged'`（保留行记录与 `external_msg_id` 以防 Sidecar 异常回放导致重复消费，超 90 天可再彻底删除已 `purged` 行）。
  4. 清理超过 30 天的 `message_batches.merged_prompt_text` 与超过 90 天的 `llm_call_logs` / `notification_logs`。
  5. **绝不删除** `todos`、`todo_sources.excerpt_snapshot` 与 `todo_revisions`，保障待办资产与最小来源溯源永久可查。
  6. 每周日清理后执行一次 `PRAGMA incremental_vacuum` 或 `PRAGMA optimize`。

### 5.3 SQLite 每日在线热备（每日 `03:30` 执行）
- 严禁在运行时直接 `cp noticer.db`（WAL 模式下会导致快照损坏）。
- 统一使用 Python 标准库 `sqlite3.Connection.backup()` API 在线热备份：
  ```python
  src = sqlite3.connect("/data/noticer.db")
  dst = sqlite3.connect(f"/data/backups/noticer_{utc_date}.db")
  with dst:
      src.backup(dst, pages=200, sleep=0.05)  # 分页节流，不阻塞线上写入
  dst.close()
  src.close()
  ```
- 备份完成后使用 `gzip` 压缩为 `noticer_YYYYMMDD.db.gz`，做一次 `PRAGMA integrity_check` 校验，并按日期轮转保留最近 **7 份** 快照。
