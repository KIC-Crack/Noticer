import asyncio

from watchfiles import awatch


async def watch(path, wake):
    if path and path.parent.is_dir():
        async for _ in awatch(
            path.parent,
            recursive=False,
            debounce=300,
            step=75,
            watch_filter=lambda _change, name: name in (str(path), str(path) + "-wal"),
        ):
            wake.set()


async def next_poll(wake, interval=5):
    try:
        await asyncio.wait_for(wake.wait(), interval)
    except TimeoutError:
        pass
    wake.clear()
