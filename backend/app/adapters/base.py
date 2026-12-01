from abc import ABC, abstractmethod

from app.schemas import NormalizedMessage


class BasePullAdapter(ABC):
    platform: str

    @abstractmethod
    async def sync_channels(self, config: dict) -> list[dict]:
        """Return newly discovered channel metadata."""

    @abstractmethod
    async def poll(self, config: dict, cursor: dict) -> tuple[list[NormalizedMessage], dict]:
        """Return a batch and the cursor to persist once ingestion succeeds."""

    @abstractmethod
    async def health_check(self, config: dict) -> tuple[str, str]:
        """Return the current adapter state and a short explanation."""
