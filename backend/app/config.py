from ipaddress import ip_address, ip_network
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from cryptography.fernet import Fernet
from pydantic import AliasChoices, Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        extra="ignore",
        hide_input_in_errors=True,
        populate_by_name=True,
    )

    database_url: str = "sqlite+aiosqlite:///./data/noticer.db"
    noticer_timezone: str = "Asia/Shanghai"
    noticer_domain: str = ""
    noticer_public_base_url: str = ""
    noticer_local_host: str = "127.0.0.1"
    noticer_local_port: int = Field(8000, ge=1, le=65535)
    noticer_public_port: int = Field(8080, ge=0, le=65535)
    noticer_ingest_host: str = Field(
        "", validation_alias=AliasChoices("noticer_ingest_host", "noticer_ingest_bind_host")
    )
    noticer_ingest_port: int = Field(8001, ge=1, le=65535)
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
    muse_outbox_stale_minutes: int = Field(10, ge=1, le=1440)
    raw_message_retention_days: int = Field(30, ge=1, le=365)
    sqlite_cache_size_kb: int = Field(16000, ge=1000, le=100000)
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
        if not ip_address(self.noticer_local_host).is_loopback:
            raise ValueError("本地全量口须绑定回环 IP")
        if self.noticer_ingest_host:
            address = ip_address(self.noticer_ingest_host)
            private_ranges = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10", "fc00::/7")
            if not address.is_loopback and not any(address in ip_network(net) for net in private_ranges):
                raise ValueError("分离采集口须绑定明确的内网 IP")
        if self.noticer_public_base_url:
            url = urlsplit(self.noticer_public_base_url)
            if (
                url.scheme != "https"
                or not url.hostname
                or url.username is not None
                or url.query
                or url.fragment
                or any(c.isspace() for c in self.noticer_public_base_url)
            ):
                raise ValueError("对外基址须为完整 HTTPS URL")
        return self

    def public_origin(self, fallback=""):
        if self.noticer_public_base_url:
            return self.noticer_public_base_url.rstrip("/")
        if self.noticer_domain and not self.noticer_domain.startswith(":"):
            domain = self.noticer_domain.rstrip("/")
            return domain if domain.startswith(("http://", "https://")) else f"https://{domain}"
        return fallback.rstrip("/")

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.noticer_timezone)
