"""Tests for the Studio ingress fixed port map (research R12, plan Part 2; task T-B21).

The ingress publishes four loopback ports and forwards raw TCP to a fixed upstream per port.
The table is a code constant; the only outside input is an env var that *selects* rows.
"""

from __future__ import annotations

import asyncio
import socket
import sys
from pathlib import Path

import pytest

IMAGES_DIR = Path(__file__).resolve().parents[1] / "images"
if str(IMAGES_DIR) not in sys.path:
    sys.path.insert(0, str(IMAGES_DIR))

import ingress

EXPECTED = {
    8787: ("review", 8787),
    8788: ("forgejo", 3000),
    8789: ("ide", 8080),
    8790: ("preview", 8790),
}


def test_route_table_is_the_fixed_constant():
    assert {r.listen: (r.host, r.port) for r in ingress.ROUTES} == EXPECTED
    assert len(ingress.ROUTES) == 4
    assert isinstance(ingress.ROUTES, tuple)


def test_default_selects_all_routes():
    assert [r.listen for r in ingress.select_routes({})] == [8787, 8788, 8789, 8790]


@pytest.mark.parametrize(("value", "ports"), [
    ("8787", [8787]),
    ("8787,8790", [8787, 8790]),
    (" 8790 , 8787 ", [8787, 8790]),
    ("8789,8789", [8789]),
])
def test_env_selects_rows_from_table(value, ports):
    routes = ingress.select_routes({"STUDIO_INGRESS_PORTS": value})
    assert [r.listen for r in routes] == ports
    assert all((r.host, r.port) == EXPECTED[r.listen] for r in routes)


@pytest.mark.parametrize("value", [
    "", ",", "8791", "80", "8787:evil:22", "review:8787", "8787,1234", "abc", "8787;8788",
])
def test_env_rejects_anything_not_in_table(value):
    with pytest.raises(ValueError):
        ingress.select_routes({"STUDIO_INGRESS_PORTS": value})


def test_legacy_slice_a_target_selects_review_only():
    routes = ingress.select_routes({"STUDIO_INGRESS_TARGET": "review:8787"})
    assert [(r.listen, r.host, r.port) for r in routes] == [(8787, "review", 8787)]


@pytest.mark.parametrize("value", [
    "evil.example:8787", "review:22", "host.docker.internal:4000", "forgejo:3000x", "",
])
def test_legacy_target_cannot_add_upstreams(value):
    with pytest.raises(ValueError):
        ingress.select_routes({"STUDIO_INGRESS_TARGET": value})


def test_legacy_and_new_env_together_rejected():
    with pytest.raises(ValueError):
        ingress.select_routes({"STUDIO_INGRESS_TARGET": "review:8787",
                               "STUDIO_INGRESS_PORTS": "8787"})


def test_unrelated_env_is_ignored():
    env = {"STUDIO_INGRESS_HOST": "evil", "TARGET": "x:1", "STUDIO_INGRESS_ROUTES": "1->evil:2"}
    assert [r.listen for r in ingress.select_routes(env)] == [8787, 8788, 8789, 8790]


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def _echo_server(tag: bytes):
    async def handle(reader, writer):
        data = await reader.read(65536)
        writer.write(tag + data)
        await writer.drain()
        writer.close()
    return await asyncio.start_server(handle, "127.0.0.1", 0)


async def _roundtrip(port: int, payload: bytes) -> bytes:
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(payload)
    await writer.drain()
    writer.write_eof()
    data = await asyncio.wait_for(reader.read(), 5)
    writer.close()
    return data


def test_forwards_raw_bytes_per_port_without_parsing():
    async def scenario():
        up_a = await _echo_server(b"A:")
        up_b = await _echo_server(b"B:")
        dead = _free_port()
        bindings = [
            (0, ("127.0.0.1", up_a.sockets[0].getsockname()[1])),
            (0, ("127.0.0.1", up_b.sockets[0].getsockname()[1])),
            (0, ("127.0.0.1", dead)),
        ]
        servers = await ingress.start_listeners(bindings, "127.0.0.1")
        ports = [s.sockets[0].getsockname()[1] for s in servers]
        try:
            garbage = b"\x00\xffNOT HTTP AT ALL\r\n\r\n"
            assert await _roundtrip(ports[0], garbage) == b"A:" + garbage
            assert await _roundtrip(ports[1], b"GET / HTTP/1.1\r\nHost: evil\r\n\r\n") == (
                b"B:GET / HTTP/1.1\r\nHost: evil\r\n\r\n")
            # Unreachable upstream: connection closed, no bytes, no detail.
            assert await _roundtrip(ports[2], b"hello") == b""
        finally:
            for s in (*servers, up_a, up_b):
                s.close()
                await s.wait_closed()

    asyncio.run(scenario())


def test_source_has_no_http_parsing_or_extra_config():
    source = (IMAGES_DIR / "ingress.py").read_text(encoding="utf-8")
    for needle in ("http.server", "http.client", "urllib", "argv", "readline("):
        assert needle not in source
    env_reads = [line for line in source.splitlines() if "environ" in line and "get(" in line]
    assert all("STUDIO_INGRESS_PORTS" in line or "STUDIO_INGRESS_TARGET" in line
               or "LEGACY_ENV" in line or "SELECT_ENV" in line for line in env_reads)


def test_dockerfile_runs_unprivileged_and_exposes_only_table_ports():
    text = (IMAGES_DIR / "ingress.Dockerfile").read_text(encoding="utf-8")
    assert "USER 65532:65532" in text
    expose = [line for line in text.splitlines() if line.startswith("EXPOSE")]
    assert expose == ["EXPOSE 8787 8788 8789 8790"]
