"""AetherWorks Studio ingress: fixed TCP forwards from loopback ports to Studio services.

This is the only Studio service on a network that can publish host ports (research R8, R12;
constitution VI v1.1.0: one ingress service publishing loopback-only ports). Compose publishes
each listen port on the host as ``127.0.0.1:<port>`` only. Each port copies bytes to one fixed
upstream from the constant table ``ROUTES``:

    8787 -> review:8787    Studio (WebUI + sidecars)
    8788 -> forgejo:3000   Forgejo web
    8789 -> ide:8080       code-server
    8790 -> preview:8790   revision preview

The ingress does not parse HTTP or read headers; the browser cannot choose an upstream. The only
outside input is ``STUDIO_INGRESS_PORTS`` (comma-separated listen ports), which *selects* rows
of the table; anything not in the table is a startup error. Default: every row. For slice A
compatibility, ``STUDIO_INGRESS_TARGET=review:8787`` is accepted and selects the 8787 row only.
"""

from __future__ import annotations

import asyncio
import os
import signal
import sys
from collections.abc import Iterable, Mapping
from typing import NamedTuple


class Route(NamedTuple):
    listen: int
    host: str
    port: int


ROUTES: tuple[Route, ...] = (
    Route(8787, "review", 8787),
    Route(8788, "forgejo", 3000),
    Route(8789, "ide", 8080),
    Route(8790, "preview", 8790),
)
SELECT_ENV = "STUDIO_INGRESS_PORTS"
LEGACY_ENV = "STUDIO_INGRESS_TARGET"
LEGACY_TARGETS = {"review:8787": 8787}

LISTEN_HOST = "0.0.0.0"  # inside the container; the host publish bindings are 127.0.0.1
CONNECT_TIMEOUT = 10
CHUNK = 64 * 1024


def select_routes(environ: Mapping[str, str]) -> tuple[Route, ...]:
    """Return the table rows selected by the environment (never anything outside ``ROUTES``)."""
    by_port = {route.listen: route for route in ROUTES}
    ports_value = environ.get(SELECT_ENV)
    legacy_value = environ.get(LEGACY_ENV)
    if ports_value is not None and legacy_value is not None:
        raise ValueError(f"set {SELECT_ENV} or {LEGACY_ENV}, not both")
    if legacy_value is not None:
        if legacy_value.strip() not in LEGACY_TARGETS:
            raise ValueError(f"{LEGACY_ENV} may only be one of {sorted(LEGACY_TARGETS)}")
        return (by_port[LEGACY_TARGETS[legacy_value.strip()]],)
    if ports_value is None:
        return ROUTES
    selected: set[int] = set()
    for item in ports_value.split(","):
        item = item.strip()
        if not item.isdigit() or int(item) not in by_port:
            raise ValueError(f"{SELECT_ENV} entries must be listen ports from {sorted(by_port)}")
        selected.add(int(item))
    if not selected:
        raise ValueError(f"{SELECT_ENV} selects no route")
    return tuple(route for route in ROUTES if route.listen in selected)


async def pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while data := await reader.read(CHUNK):
            writer.write(data)
            await writer.drain()
    except (ConnectionError, asyncio.CancelledError):
        pass
    finally:
        try:
            if writer.can_write_eof():
                writer.write_eof()
        except (OSError, RuntimeError):
            pass


async def handle(client_r, client_w, target: tuple[str, int]) -> None:
    try:
        up_r, up_w = await asyncio.wait_for(asyncio.open_connection(*target), CONNECT_TIMEOUT)
    except (TimeoutError, OSError):
        # No body, no detail: the upstream is simply not reachable (yet).
        client_w.close()
        return
    try:
        await asyncio.gather(pipe(client_r, up_w), pipe(up_r, client_w))
    finally:
        for w in (client_w, up_w):
            w.close()


async def start_listeners(bindings: Iterable[tuple[int, tuple[str, int]]],
                          host: str = LISTEN_HOST) -> list[asyncio.base_events.Server]:
    """Start one forwarder per (listen_port, (target_host, target_port)) binding."""
    servers = []
    for listen_port, target in bindings:
        servers.append(await asyncio.start_server(
            lambda r, w, t=target: handle(r, w, t), host, listen_port))
    return servers


async def main() -> int:
    routes = select_routes(os.environ)
    servers = await start_listeners((r.listen, (r.host, r.port)) for r in routes)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:  # pragma: no cover (Windows dev hosts)
            pass
    for r in routes:
        print(f"ingress: :{r.listen} -> {r.host}:{r.port}", flush=True)
    try:
        await stop.wait()
    finally:
        for server in servers:
            server.close()
            await server.wait_closed()
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
