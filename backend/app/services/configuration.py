import json
from typing import Literal

from cryptography.fernet import Fernet
from pydantic import BaseModel, Field, HttpUrl, model_validator
from sqlalchemy import select

from app.db.models import SystemConfig
from app.schemas import Pattern

MASK = "********"


class ModelProfile(BaseModel):
    provider_name: str = Field("openai-compatible", max_length=64)
    base_url: HttpUrl | None = None
    api_key: str = Field("", max_length=8192)
    model: str = Field("", max_length=128)
    temperature: float = Field(0.1, ge=0, le=2)
    max_tokens: int = Field(2048, ge=64, le=16384)
    timeout_seconds: int = Field(45, ge=1, le=120)
    supports_json_object: bool = True


class SMTPConfig(BaseModel):
    host: str = ""
    port: int = Field(587, ge=1, le=65535)
    username: str = ""
    password: str = Field("", max_length=8192)
    sender: str = ""
    recipient: str = ""
    security: Literal["starttls", "tls", "plain"] = "starttls"


class RuntimeConfig(BaseModel):
    text_profile: ModelProfile = Field(default_factory=ModelProfile)
    vision_profile: ModelProfile = Field(default_factory=ModelProfile)
    auto_accept_threshold: float = Field(0.80, ge=0, le=1)
    inbox_threshold: float = Field(0.45, ge=0, le=1)
    enable_pii_redaction: bool = True
    pii_custom_regexes: list[Pattern] = Field(default_factory=list, max_length=20)
    retention_days: int = Field(30, ge=1, le=365)
    muse_push_mode: Literal["webhook", "outbox_file", "both"] = "webhook"
    muse_webhook_url: HttpUrl | None = None
    muse_webhook_secret: str = Field("", max_length=8192)
    fallback_webhook_url: HttpUrl | None = None
    smtp: SMTPConfig = Field(default_factory=SMTPConfig)

    @model_validator(mode="after")
    def validate_thresholds(self):
        if self.inbox_threshold > self.auto_accept_threshold:
            raise ValueError("收件箱阈值必须小于或等于自动接受阈值")
        return self


SECRET_FIELDS = (
    ("text_profile", "api_key"),
    ("vision_profile", "api_key"),
    ("smtp", "password"),
    ("muse_webhook_secret",),
)


def get_parent(data, path):
    for key in path[:-1]:
        data = data[key]
    return data, path[-1]


async def load_config(db, settings) -> RuntimeConfig:
    config = RuntimeConfig(
        retention_days=settings.raw_message_retention_days,
        muse_push_mode=settings.muse_push_mode,
        muse_webhook_url=settings.muse_webhook_url or None,
        muse_webhook_secret=(
            settings.noticer_muse_webhook_secret.get_secret_value()
            if settings.noticer_muse_webhook_secret
            else ""
        ),
    ).model_dump(mode="json")
    rows = {row.key: row for row in (await db.scalars(select(SystemConfig))).all()}
    if "runtime" in rows:
        # Merge nested settings so newly introduced fields keep their defaults.
        for key, value in rows["runtime"].value_json.items():
            if isinstance(value, dict) and isinstance(config.get(key), dict):
                config[key].update(value)
            else:
                config[key] = value
    fernet = Fernet(settings.noticer_master_key.get_secret_value())
    for path in SECRET_FIELDS:
        if row := rows.get(".".join(path)):
            parent, key = get_parent(config, path)
            parent[key] = json.loads(fernet.decrypt(row.value_json.encode()))
    return RuntimeConfig.model_validate(config)


async def save_config(db, settings, config: RuntimeConfig):
    data = config.model_dump(mode="json")
    fernet = Fernet(settings.noticer_master_key.get_secret_value())
    for path in SECRET_FIELDS:
        parent, key = get_parent(data, path)
        value = parent.pop(key)
        if value != MASK:
            cipher = fernet.encrypt(json.dumps(value).encode()).decode()
            await db.merge(SystemConfig(key=".".join(path), value_json=cipher, is_secret=True))
    await db.merge(SystemConfig(key="runtime", value_json=data, is_secret=False))


def public_config(config: RuntimeConfig):
    data = config.model_dump(mode="json")
    for path in SECRET_FIELDS:
        parent, key = get_parent(data, path)
        parent[key] = MASK if parent[key] else ""
    return data
