from pathlib import Path
from zoneinfo import ZoneInfo

from cryptography.fernet import Fernet
from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", hide_input_in_errors=True)

    database_url: str = "sqlite+aiosqlite:///./data/noticer.db"
    noticer_timezone: str = "Asia/Shanghai"
    noticer_domain: str = ""
    noticer_secure_cookie: bool = True
    noticer_trust_proxy: bool = False
    noticer_master_key: SecretStr
    noticer_jwt_secret: SecretStr
    noticer_admin_username: str = Field("admin", max_length=64)
    noticer_admin_init_password: SecretStr
    noticer_adapter_token: SecretStr | None = None
    noticer_muse_api_token: SecretStr | None = None
    noticer_bridge_secret: SecretStr | None = None
    noticer_muse_webhook_secret: SecretStr | None = None
    wechat_bridge_url: str = ""
    muse_push_mode: str = "webhook"
    muse_webhook_url: str = ""
    muse_webhook_timeout_sec: int = Field(15, ge=1, le=120)
    raw_message_retention_days: int = Field(30, ge=1, le=365)
    backup_keep_days: int = Field(7, ge=1, le=90)
    media_cache_dir: Path = Path("data/media_cache")
    backup_dir: Path = Path("data/backups")
    muse_outbox_dir: Path = Path("data/muse_outbox")
    frontend_dist: Path = Path("../frontend/dist")
    scheduler_enabled: bool = True

    @model_validator(mode="after")
    def validate_runtime(self):
        ZoneInfo(self.noticer_timezone)
        Fernet(self.noticer_master_key.get_secret_value())
        if len(self.noticer_jwt_secret.get_secret_value()) < 32:
            raise ValueError("JWT 密钥至少需要 32 个字符")
        if len(self.noticer_admin_init_password.get_secret_value()) < 12:
            raise ValueError("初始密码至少需要 12 个字符")
        return self

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.noticer_timezone)
