from datetime import datetime

from sqlalchemy import JSON, Boolean, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app.db.session import UTCTime, new_id, now


class Base(DeclarativeBase):
    type_annotation_map = {datetime: UTCTime, dict: JSON, list: JSON}

    def as_dict(self):
        return {field.key: getattr(self, field.key) for field in self.__mapper__.column_attrs}


class Identified:
    id: Mapped[str] = mapped_column(String(26), primary_key=True, default=new_id)


class Created:
    created_at: Mapped[datetime] = mapped_column(default=now)


class Updated:
    updated_at: Mapped[datetime] = mapped_column(default=now, onupdate=now)


class Adapter(Identified, Created, Updated, Base):
    __tablename__ = "platform_adapters"
    platform: Mapped[str] = mapped_column(String(32), unique=True)
    display_name: Mapped[str] = mapped_column(String(64))
    ingest_mode: Mapped[str] = mapped_column(String(16))
    endpoint_url: Mapped[str | None] = mapped_column(String(255))
    token_hash: Mapped[str] = mapped_column(String(128))
    is_enabled: Mapped[bool] = mapped_column(default=True)
    health_status: Mapped[str] = mapped_column(String(32), default="offline")
    status_detail: Mapped[str | None] = mapped_column(Text)
    cursor_state_json: Mapped[dict] = mapped_column(default=dict)
    config_json: Mapped[dict] = mapped_column(default=dict)
    last_heartbeat_at: Mapped[datetime | None]
    last_message_at: Mapped[datetime | None]


class Channel(Identified, Created, Updated, Base):
    __tablename__ = "monitored_channels"
    __table_args__ = (UniqueConstraint("platform", "external_channel_id"),)
    platform: Mapped[str] = mapped_column(String(32))
    external_channel_id: Mapped[str] = mapped_column(String(128))
    channel_type: Mapped[str] = mapped_column(String(32))
    display_name: Mapped[str] = mapped_column(String(128))
    alias_name: Mapped[str | None] = mapped_column(String(128))
    is_enabled: Mapped[bool] = mapped_column(default=False)
    filter_mode: Mapped[str] = mapped_column(String(32), default="all")
    filter_rules_json: Mapped[dict] = mapped_column(default=dict)
    window_seconds: Mapped[int] = mapped_column(default=75)
    default_category: Mapped[str | None] = mapped_column(String(64))
    member_count: Mapped[int | None]
    last_synced_at: Mapped[datetime | None]


class Batch(Identified, Created, Updated, Base):
    __tablename__ = "message_batches"
    channel_id: Mapped[str] = mapped_column(ForeignKey("monitored_channels.id", ondelete="CASCADE"))
    group_key: Mapped[str] = mapped_column(String(160))
    status: Mapped[str] = mapped_column(String(32), default="accumulating")
    message_count: Mapped[int] = mapped_column(default=0)
    window_started_at: Mapped[datetime]
    window_expires_at: Mapped[datetime]
    window_hard_cap_at: Mapped[datetime]
    merged_prompt_text: Mapped[str | None] = mapped_column(Text)
    ai_decision_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    retry_count: Mapped[int] = mapped_column(default=0)
    last_error: Mapped[str | None] = mapped_column(Text)
    processed_at: Mapped[datetime | None]


class RawMessage(Identified, Base):
    __tablename__ = "raw_messages"
    __table_args__ = (UniqueConstraint("platform", "external_msg_id"),)
    platform: Mapped[str] = mapped_column(String(32))
    external_msg_id: Mapped[str] = mapped_column(String(128))
    channel_id: Mapped[str] = mapped_column(ForeignKey("monitored_channels.id", ondelete="CASCADE"))
    batch_id: Mapped[str | None] = mapped_column(ForeignKey("message_batches.id", ondelete="SET NULL"))
    sender_external_id: Mapped[str] = mapped_column(String(128))
    sender_name: Mapped[str] = mapped_column(String(128))
    msg_type: Mapped[str] = mapped_column(String(32))
    content_text: Mapped[str | None] = mapped_column(Text)
    vision_text: Mapped[str | None] = mapped_column(Text)
    quote_msg_ext_id: Mapped[str | None] = mapped_column(String(128))
    quote_excerpt: Mapped[str | None] = mapped_column(Text)
    card_title: Mapped[str | None] = mapped_column(String(255))
    card_description: Mapped[str | None] = mapped_column(Text)
    card_url: Mapped[str | None] = mapped_column(Text)
    media_local_path: Mapped[str | None] = mapped_column(String(512))
    media_meta_json: Mapped[dict] = mapped_column(default=dict)
    is_at_all: Mapped[bool] = mapped_column(default=False)
    is_at_me: Mapped[bool] = mapped_column(default=False)
    is_announcement: Mapped[bool] = mapped_column(default=False)
    process_status: Mapped[str] = mapped_column(String(32), default="received")
    filter_reason: Mapped[str | None] = mapped_column(String(128))
    sent_at: Mapped[datetime]
    received_at: Mapped[datetime] = mapped_column(default=now)
    expires_at: Mapped[datetime]


class Todo(Identified, Created, Updated, Base):
    __tablename__ = "todos"
    title: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text, default="")
    category: Mapped[str] = mapped_column(String(64), default="未分类")
    tags_json: Mapped[list] = mapped_column(default=list)
    due_at: Mapped[datetime | None]
    due_precision: Mapped[str] = mapped_column(String(16), default="none")
    due_raw_text: Mapped[str | None] = mapped_column(String(128))
    priority: Mapped[str] = mapped_column(String(16), default="medium")
    status: Mapped[str] = mapped_column(String(32), default="todo")
    confidence: Mapped[float] = mapped_column(Float, default=1.0)
    ai_reasoning: Mapped[str | None] = mapped_column(Text)
    action_url: Mapped[str | None] = mapped_column(Text)
    requires_manual_check: Mapped[bool] = mapped_column(default=False)
    manual_check_reason: Mapped[str | None] = mapped_column(String(255))
    semantic_fingerprint: Mapped[str | None] = mapped_column(String(128))
    primary_platform: Mapped[str] = mapped_column(String(32), default="wechat_linux")
    primary_channel_name: Mapped[str] = mapped_column(String(128), default="")
    source_count: Mapped[int] = mapped_column(default=0)
    version: Mapped[int] = mapped_column(default=1)
    completed_at: Mapped[datetime | None]


class TodoSource(Identified, Created, Base):
    __tablename__ = "todo_sources"
    __table_args__ = (UniqueConstraint("todo_id", "raw_message_id"),)
    todo_id: Mapped[str] = mapped_column(ForeignKey("todos.id", ondelete="CASCADE"))
    raw_message_id: Mapped[str | None] = mapped_column(ForeignKey("raw_messages.id", ondelete="SET NULL"))
    platform: Mapped[str] = mapped_column(String(32))
    channel_name: Mapped[str] = mapped_column(String(128))
    sender_name: Mapped[str] = mapped_column(String(128))
    source_role: Mapped[str] = mapped_column(String(32), default="origin")
    excerpt_snapshot: Mapped[str] = mapped_column(String(400))
    sent_at: Mapped[datetime]


class TodoRevision(Identified, Created, Base):
    __tablename__ = "todo_revisions"
    todo_id: Mapped[str] = mapped_column(ForeignKey("todos.id", ondelete="CASCADE"))
    actor: Mapped[str] = mapped_column(String(32))
    action: Mapped[str] = mapped_column(String(32))
    trigger_msg_id: Mapped[str | None] = mapped_column(ForeignKey("raw_messages.id", ondelete="SET NULL"))
    summary: Mapped[str] = mapped_column(String(255))
    diff_json: Mapped[dict] = mapped_column(default=dict)


class NotificationRule(Identified, Updated, Base):
    __tablename__ = "notification_rules"
    morning_digest_cron: Mapped[str] = mapped_column(String(64), default="30 8 * * *")
    evening_digest_cron: Mapped[str] = mapped_column(String(64), default="0 21 * * *")
    urgent_ddl_hours: Mapped[int] = mapped_column(default=24)
    countdown_hours_json: Mapped[list] = mapped_column(default=lambda: [24, 2])
    quiet_hours_start: Mapped[str | None] = mapped_column(String(8), default="23:30")
    quiet_hours_end: Mapped[str | None] = mapped_column(String(8), default="07:30")
    digest_include_inbox: Mapped[bool] = mapped_column(default=True)
    primary_channel: Mapped[str] = mapped_column(String(32), default="muse_ilink")
    fallback_channel: Mapped[str | None] = mapped_column(String(32), default="smtp")


class NotificationLog(Identified, Created, Base):
    __tablename__ = "notification_logs"
    idempotency_key: Mapped[str] = mapped_column(String(160), unique=True)
    event_type: Mapped[str] = mapped_column(String(48))
    channel: Mapped[str] = mapped_column(String(32))
    todo_id: Mapped[str | None] = mapped_column(ForeignKey("todos.id", ondelete="SET NULL"))
    title: Mapped[str] = mapped_column(String(200))
    payload_json: Mapped[dict]
    status: Mapped[str] = mapped_column(String(32), default="pending")
    attempt_count: Mapped[int] = mapped_column(default=0)
    last_error: Mapped[str | None] = mapped_column(Text)
    sent_at: Mapped[datetime | None]


class LLMCallLog(Identified, Created, Base):
    __tablename__ = "llm_call_logs"
    batch_id: Mapped[str | None] = mapped_column(ForeignKey("message_batches.id", ondelete="SET NULL"))
    task_type: Mapped[str] = mapped_column(String(32))
    provider_name: Mapped[str] = mapped_column(String(64))
    model_name: Mapped[str] = mapped_column(String(128))
    prompt_tokens: Mapped[int] = mapped_column(default=0)
    completion_tokens: Mapped[int] = mapped_column(default=0)
    latency_ms: Mapped[int] = mapped_column(default=0)
    status: Mapped[str] = mapped_column(String(16))
    error_message: Mapped[str | None] = mapped_column(Text)


class SystemConfig(Updated, Base):
    __tablename__ = "system_configs"
    key: Mapped[str] = mapped_column(String(128), primary_key=True)
    value_json: Mapped[object] = mapped_column(JSON)
    is_secret: Mapped[bool] = mapped_column(Boolean, default=False)
    description: Mapped[str | None] = mapped_column(String(255))


class AuthUser(Identified, Created, Updated, Base):
    __tablename__ = "auth_users"
    username: Mapped[str] = mapped_column(String(64), unique=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    token_version: Mapped[int] = mapped_column(Integer, default=1)
    ics_token_hash: Mapped[str] = mapped_column(String(128))
    last_login_at: Mapped[datetime | None]


class HealthEvent(Identified, Created, Base):
    __tablename__ = "adapter_health_events"
    platform: Mapped[str] = mapped_column(String(32))
    prev_status: Mapped[str] = mapped_column(String(32))
    new_status: Mapped[str] = mapped_column(String(32))
    reason: Mapped[str | None] = mapped_column(Text)
    alert_sent: Mapped[bool] = mapped_column(default=False)


Index("idx_channels_platform_enabled", Channel.platform, Channel.is_enabled)
Index("idx_raw_messages_channel_sent", RawMessage.channel_id, RawMessage.sent_at.desc())
Index("idx_raw_messages_batch", RawMessage.batch_id)
Index(
    "idx_raw_messages_expires",
    RawMessage.expires_at,
    sqlite_where=RawMessage.process_status != "purged",
    postgresql_where=RawMessage.process_status != "purged",
)
Index("idx_batches_status_expires", Batch.status, Batch.window_expires_at)
Index("idx_batches_group_status", Batch.group_key, Batch.status)
Index("idx_todos_status_due", Todo.status, Todo.due_at)
Index("idx_todos_priority_status", Todo.priority, Todo.status)
Index("idx_todos_updated", Todo.updated_at.desc())
Index("idx_todo_sources_todo", TodoSource.todo_id, TodoSource.sent_at)
Index("idx_revisions_todo", TodoRevision.todo_id, TodoRevision.created_at.desc())
Index("idx_notify_logs_status", NotificationLog.status, NotificationLog.created_at.desc())
Index("idx_llm_logs_created", LLMCallLog.created_at.desc())
Index("idx_health_events_platform", HealthEvent.platform, HealthEvent.created_at.desc())
