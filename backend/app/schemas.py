from typing import Annotated, Literal

import regex
from pydantic import AfterValidator, AwareDatetime, BaseModel, Field, HttpUrl, StringConstraints

Platform = Literal["wechat_linux", "dingtalk", "chaoxing", "email", "custom_webhook"]
ChannelType = Literal["group", "direct", "official_account", "course"]
HealthStatus = Literal["online", "waiting_qr_login", "key_extracting", "degraded", "offline"]
MessageType = Literal[
    "text", "announcement", "image", "card", "file", "voice", "video", "system", "recalled", "unknown"
]
TodoStatus = Literal["pending_confirm", "todo", "in_progress", "done", "ignored", "cancelled"]
Priority = Literal["urgent", "high", "medium", "low"]
Precision = Literal["exact_minute", "exact_date", "fuzzy", "none"]
NotifyChannel = Literal["muse_ilink", "smtp", "webhook"]
NotifyEvent = Literal[
    "daily_digest_morning",
    "daily_digest_evening",
    "urgent_todo_created",
    "todo_updated",
    "ddl_countdown",
    "adapter_offline",
    "adapter_recovered",
    "system_alert",
]

Nonempty = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]
Name = Annotated[str, StringConstraints(max_length=128)]
Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Pattern = Annotated[
    str,
    StringConstraints(min_length=1, max_length=300),
    AfterValidator(lambda pattern: validate_regex(pattern)),
]


def validate_regex(pattern: str) -> str:
    try:
        regex.compile(pattern)
    except regex.error as exc:
        raise ValueError("无效正则表达式") from exc
    return pattern


class Quote(BaseModel):
    external_msg_id: Name | None = None
    sender_name: Name | None = None
    excerpt: str = Field(max_length=1000)


class Card(BaseModel):
    card_type: Literal["link", "miniprogram", "merged_forward", "other"] = "link"
    title: str = Field(max_length=255)
    description: str | None = Field(None, max_length=1000)
    url: str | None = Field(None, max_length=2048)
    app_name: Name | None = None


class Media(BaseModel):
    media_id: Name | None = None
    filename: str | None = Field(None, max_length=255)
    mime_type: Name | None = None
    size_bytes: int | None = Field(None, ge=0)
    duration_sec: int | None = Field(None, ge=0)


class NormalizedMessage(BaseModel):
    platform: Platform
    external_msg_id: Nonempty
    external_channel_id: Nonempty
    channel_type: ChannelType
    channel_name: Name
    sender_external_id: Name
    sender_name: Name
    msg_type: MessageType
    content_text: str | None = Field(None, max_length=25000)
    quote: Quote | None = None
    card: Card | None = None
    media: Media | None = None
    is_at_all: bool = False
    is_at_me: bool = False
    is_announcement: bool = False
    recalled_external_msg_id: Nonempty | None = None
    sent_at: AwareDatetime
    raw_extra: dict = Field(default_factory=dict)


class IngestRequest(BaseModel):
    platform: Platform
    cursor_snapshot: dict = Field(default_factory=dict)
    messages: list[NormalizedMessage] = Field(min_length=1, max_length=50)


class ChannelInfo(BaseModel):
    external_channel_id: Nonempty
    channel_type: ChannelType
    display_name: Nonempty
    member_count: int | None = Field(None, ge=0)


class ChannelSync(BaseModel):
    channels: list[ChannelInfo] = Field(max_length=2000)


class Heartbeat(BaseModel):
    health_status: HealthStatus
    status_detail: str | None = Field(None, max_length=500)
    cursor_snapshot: dict | None = None
    last_message_at: AwareDatetime | None = None
    metrics: dict = Field(default_factory=dict)


class FilterRules(BaseModel):
    allow_senders: list[Nonempty] = Field(default_factory=list, max_length=100)
    block_senders: list[Nonempty] = Field(default_factory=list, max_length=100)
    always_pass_announcement: bool = True
    always_pass_at_all: bool = True
    always_pass_at_me: bool = True
    include_keywords: list[Nonempty] = Field(default_factory=list, max_length=100)
    include_regexes: list[Pattern] = Field(default_factory=list, max_length=20)
    exclude_keywords: list[Nonempty] = Field(
        default_factory=lambda: ["收到", "好的", "谢谢老师", "辛苦了", "哈哈哈", "1"],
        max_length=100,
    )
    enable_image_vision: bool = True
    min_text_length: int = Field(4, ge=0, le=100)
    group_by_sender: bool = False


class ChannelPatch(BaseModel):
    alias_name: Name | None = None
    is_enabled: bool | None = None
    filter_mode: Literal["all", "rule_match"] | None = None
    filter_rules: FilterRules | None = None
    window_seconds: int | None = Field(None, ge=1, le=180)
    default_category: str | None = Field(None, max_length=64)


class TodoFields(BaseModel):
    title: Title | None = None
    description: str | None = Field(None, max_length=10000)
    category: str | None = Field(None, min_length=1, max_length=64)
    tags: list[Nonempty] | None = Field(None, max_length=30)
    due_at: AwareDatetime | None = None
    due_precision: Precision | None = None
    priority: Priority | None = None
    action_url: HttpUrl | None = None


class TodoCreate(TodoFields):
    title: Title


class TodoPatch(TodoFields):
    version: int = Field(ge=1)
    status: TodoStatus | None = None


class Confirm(BaseModel):
    title: Title | None = None
    due_at: AwareDatetime | None = None
    priority: Priority | None = None
    category: str | None = Field(None, min_length=1, max_length=64)


class Dismiss(BaseModel):
    reason: str | None = Field(None, max_length=250)
