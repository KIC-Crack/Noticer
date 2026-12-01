import asyncio
import logging
from contextlib import aclosing
from pathlib import Path

from watchfiles import awatch

logger = logging.getLogger(__name__)


def directory_identity(folder):
    if folder is None:
        return None
    try:
        status = folder.stat()
    except OSError:
        return None
    return folder, status.st_dev, status.st_ino


async def watch(path, wake, *, recursive=False, locate=None, poll_interval=3):
    if path is None:
        return

    def target():
        if locate is not None:
            return locate()
        return path if recursive else path.parent

    def accepts(_change, filename):
        candidate = Path(filename)
        if recursive:
            return candidate.suffix == ".db" or candidate.name.endswith("-wal")
        return candidate in (path, path.with_name(path.name + "-wal"))

    while True:
        folder = target()
        generation = directory_identity(folder)
        if generation is None:
            await asyncio.sleep(poll_interval)
            continue
        try:
            async with aclosing(
                awatch(
                    folder,
                    recursive=recursive,
                    debounce=300,
                    step=75,
                    watch_filter=accepts,
                    yield_on_timeout=True,
                    rust_timeout=max(100, int(poll_interval * 1000)),
                )
            ) as changes:
                wake.set()
                async for events in changes:
                    if directory_identity(target()) != generation:
                        break
                    if events:
                        wake.set()
        except (OSError, RuntimeError) as exc:
            logger.debug("Database watcher reconnecting (%s)", type(exc).__name__)
            await asyncio.sleep(poll_interval)


async def next_poll(wake, interval=5):
    try:
        await asyncio.wait_for(wake.wait(), interval)
    except TimeoutError:
        pass
    wake.clear()
