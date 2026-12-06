"""AetherWorks Studio ingress: a fixed TCP forwarder to the review container.

This is the only Studio service on a network that can publish a host port (research R8).
It listens on 0.0.0.0:8787 inside its own container (Compose publishes it on the host as
127.0.0.1:8787 only) and copies bytes to one fixed upstream, ``STUDIO_INGRESS_TARGET``
(``host:port``, default ``review:8787``). It does not parse HTTP, read headers, or take any
other configuration; the browser cannot choose an upstream.
"""

from __future__ import annotations

import asyncio
import os
import re
import signal
import sys

LISTEN_HOST = "0.0.0.0"  # inside the container; the host publish binding is 127.0.0.1
LISTEN_PORT = 8787
TARGET_RE = re.compile(r"^([a-z0-9][a-z0-9.-]{0,62}):([0-9]{1,5})$")
CONNECT_TIMEOUT = 10
CHUNK = 64 * 1024


def parse_target(value: str) -> tuple[str, int]:
    match = TARGET_RE.match(value.strip())
    if not match or not 0 < int(match.group(2)) < 65536:
        raise ValueError(f"STUDIO_INGRESS_TARGET must be host:port, got {value!r}")
    return match.group(1), int(match.group(2))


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
        # No body, no detail: the upstream is simply not reachable yet.
        client_w.close()
        return
    try:
        await asyncio.gather(pipe(client_r, up_w), pipe(up_r, client_w))
    finally:
        for w in (client_w, up_w):
            w.close()


async def main() -> int:
    target = parse_target(os.environ.get("STUDIO_INGRESS_TARGET", "review:8787"))
    server = await asyncio.start_server(
        lambda r, w: handle(r, w, target), LISTEN_HOST, LISTEN_PORT)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:  # pragma: no cover (Windows dev hosts)
            pass
    print(f"ingress: :{LISTEN_PORT} -> {target[0]}:{target[1]}", flush=True)
    async with server:
        await stop.wait()
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
