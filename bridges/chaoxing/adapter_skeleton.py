"""Opt-in example for a future authorized Chaoxing pull integration."""

from app.adapters.base import BasePullAdapter
from app.adapters.registry import PullRegistry
from app.schemas import NormalizedMessage


class ChaoxingAdapterSkeleton(BasePullAdapter):
    platform = "chaoxing"

    async def sync_channels(self, config: dict) -> list[dict]:
        """Map authorized course metadata to ChannelInfo before enabling this adapter."""
        return []

    async def poll(
        self, config: dict, cursor: dict
    ) -> tuple[list[NormalizedMessage], dict]:
        """Map authorized assignment updates to stable versioned message IDs."""
        return [], cursor

    async def health_check(self, config: dict) -> tuple[str, str]:
        return "offline", "学习通采集尚未配置"


def register(registry: PullRegistry, cron: str = "*/15 * * * *") -> None:
    registry.register(ChaoxingAdapterSkeleton(), cron)
