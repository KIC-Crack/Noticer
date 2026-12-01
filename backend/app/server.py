"""Run Noticer's HTTP surfaces on one loop with one application lifespan."""

import argparse
import asyncio
import signal
import socket
from contextlib import ExitStack, contextmanager
from ipaddress import ip_address

import uvicorn

from app.config import Settings
from app.main import create_app, create_ingest_app, create_public_app


class Listener(uvicorn.Server):
    @contextmanager
    def capture_signals(self):
        # The process-wide handler stops all listeners before the shared lifespan ends.
        yield


def bind(host, port):
    address = ip_address(host)
    listener = socket.socket(socket.AF_INET6 if address.version == 6 else socket.AF_INET)
    try:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind((host, port))
    except BaseException:
        listener.close()
        raise
    return listener


@contextmanager
def shutdown_signals(stop):
    loop = asyncio.get_running_loop()
    with ExitStack() as stack:
        for sig in (signal.SIGINT, signal.SIGTERM):
            previous = signal.signal(sig, lambda *_: loop.call_soon_threadsafe(stop.set))
            stack.callback(signal.signal, sig, previous)
        yield


async def serve(settings, *, container=False):
    local = create_app(settings)
    # Docker publishes both ports on host loopback and uses the private service network internally.
    local_host = "0.0.0.0" if container else settings.noticer_local_host
    public_host = "0.0.0.0" if container else "127.0.0.1"
    surfaces = [(local_host, settings.noticer_local_port, local)]
    if settings.noticer_public_port:
        surfaces.append((public_host, settings.noticer_public_port, create_public_app(local.state)))
    if settings.noticer_ingest_host:
        surfaces.append(
            (settings.noticer_ingest_host, settings.noticer_ingest_port, create_ingest_app(local.state))
        )

    stop = asyncio.Event()
    with shutdown_signals(stop), ExitStack() as sockets:
        listeners = []
        for host, port, app in surfaces:
            sock = sockets.enter_context(bind(host, port))
            config = uvicorn.Config(
                app,
                host=host,
                port=port,
                lifespan="off",
                proxy_headers=False,
                access_log=False,
                timeout_graceful_shutdown=10,
            )
            listeners.append((Listener(config), sock))

        if stop.is_set():
            return
        async with local.router.lifespan_context(local):
            if stop.is_set():
                return
            workers = [asyncio.create_task(server.serve(sockets=[sock])) for server, sock in listeners]
            shutdown = asyncio.create_task(stop.wait())
            try:
                await asyncio.wait([*workers, shutdown], return_when=asyncio.FIRST_COMPLETED)
            finally:
                shutdown.cancel()
                for server, _ in listeners:
                    server.should_exit = True
                await asyncio.gather(*workers)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--container", action="store_true", help="bind to the Docker service network")
    args = parser.parse_args()
    asyncio.run(serve(Settings(), container=args.container))


if __name__ == "__main__":
    main()
