"""Contract tests for the preview server (contracts §11, research R12/R15; task T-B05).

The preview server serves only files of a saved revision snapshot
(``revision-snapshots/<project_id>/<sha>/``), GET/HEAD only, with a strict sandbox CSP on
every response, and never reads or sets cookies.
"""

from __future__ import annotations

import http.client
import os
import socket
import sys
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest

PREVIEW_DIR = Path(__file__).resolve().parents[1] / "preview"
if str(PREVIEW_DIR) not in sys.path:
    sys.path.insert(0, str(PREVIEW_DIR))

import preview_server

PROJECT = "prj-0123456789ab"
OTHER_PROJECT = "prj-ba9876543210"
SHA = "a" * 40
OTHER_SHA = "b" * 40
INDEX = b"<!doctype html><h1 id='review-heading'>Review panel</h1>"

EXPECTED_CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "connect-src 'none'; form-action 'none'; frame-ancestors http://127.0.0.1:8787; "
    "sandbox allow-scripts"
)
REQUIRED_HEADERS = {
    "Content-Security-Policy": EXPECTED_CSP,
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}


@pytest.fixture
def snapshots(tmp_path: Path) -> Path:
    root = tmp_path / "revision-snapshots"
    rev = root / PROJECT / SHA
    (rev / "assets").mkdir(parents=True)
    (rev / "index.html").write_bytes(INDEX)
    (rev / "styles.css").write_bytes(b"h1{color:#123}")
    (rev / "panel.js").write_bytes(b"document.title='x';")
    (rev / "assets" / "logo.svg").write_bytes(b"<svg xmlns='http://www.w3.org/2000/svg'/>")
    (rev / "LICENSE").write_bytes(b"license text")
    (rev / "run.py").write_bytes(b"print(1)")
    (rev / ".aetherworks").mkdir()
    (rev / ".aetherworks" / "brief.json").write_bytes(b'{"brief":"secret-ish"}')
    (root / PROJECT / OTHER_SHA).mkdir()
    # A working copy next to the snapshots must never be reachable.
    (tmp_path / "learner-projects" / PROJECT).mkdir(parents=True)
    (tmp_path / "learner-projects" / PROJECT / "index.html").write_bytes(b"UNSAVED")
    (tmp_path / "outside.html").write_bytes(b"OUTSIDE")
    return root


@pytest.fixture
def server(snapshots: Path) -> Iterator[tuple[str, int]]:
    httpd = preview_server.make_server(snapshots, "127.0.0.1", 0)
    thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.02},
                              daemon=True)
    thread.start()
    try:
        yield httpd.server_address[:2]
    finally:
        httpd.shutdown()
        httpd.server_close()


def request(addr, method: str, path: str, headers: dict | None = None, body: bytes | None = None):
    conn = http.client.HTTPConnection(*addr, timeout=5)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        return resp.status, resp.getheaders(), resp.read()
    finally:
        conn.close()


def raw_request(addr, data: bytes) -> bytes:
    with socket.create_connection(addr, timeout=5) as sock:
        sock.sendall(data)
        chunks = []
        while chunk := sock.recv(65536):
            chunks.append(chunk)
    return b"".join(chunks)


def assert_hardened(headers: list[tuple[str, str]]) -> None:
    names = [k.lower() for k, _ in headers]
    assert "set-cookie" not in names
    hmap = {k.lower(): v for k, v in headers}
    for name, value in REQUIRED_HEADERS.items():
        assert hmap.get(name.lower()) == value, name
    assert names.count("content-security-policy") == 1
    assert "allow-same-origin" not in hmap["content-security-policy"]


URL = f"/r/{PROJECT}/{SHA}/index.html"


def test_serves_snapshot_file_with_headers(server):
    status, headers, body = request(server, "GET", URL)
    assert status == 200
    assert body == INDEX
    assert_hardened(headers)
    hmap = {k.lower(): v for k, v in headers}
    assert hmap["content-type"].startswith("text/html")
    assert int(hmap["content-length"]) == len(INDEX)


@pytest.mark.parametrize(("name", "ctype"), [
    ("styles.css", "text/css"), ("panel.js", "text/javascript"),
    ("assets/logo.svg", "image/svg+xml"), ("LICENSE", "text/plain"),
])
def test_content_types(server, name, ctype):
    status, headers, _ = request(server, "GET", f"/r/{PROJECT}/{SHA}/{name}")
    assert status == 200
    assert {k.lower(): v for k, v in headers}["content-type"].startswith(ctype)
    assert_hardened(headers)


def test_head_has_headers_and_no_body(server):
    status, headers, body = request(server, "HEAD", URL)
    assert status == 200
    assert body == b""
    assert_hardened(headers)


def test_cookie_header_ignored_and_never_set(server):
    plain = request(server, "GET", URL)
    with_cookie = request(server, "GET", URL, {"Cookie": "hermes_session=abc; x=1"})
    assert plain[0] == with_cookie[0] == 200
    assert plain[2] == with_cookie[2]
    assert_hardened(with_cookie[1])


def test_query_string_does_not_change_result(server):
    status, headers, body = request(server, "GET", URL + "?file=../../outside.html")
    assert status == 200 and body == INDEX
    assert_hardened(headers)


@pytest.mark.parametrize("method", ["POST", "PUT", "DELETE", "PATCH", "OPTIONS", "TRACE", "FOO"])
def test_other_methods_405(server, method):
    status, headers, _ = request(server, method, URL, body=b"x" if method != "TRACE" else None)
    assert status == 405
    assert {k.lower(): v for k, v in headers}.get("allow") == "GET, HEAD"
    assert_hardened(headers)


@pytest.mark.parametrize("path", [
    "/",
    "/r/",
    f"/r/{PROJECT}/",
    f"/r/{PROJECT}/{SHA}",
    f"/r/{PROJECT}/{SHA}/",                       # no directory listing
    f"/r/{PROJECT}/{SHA}/assets",
    f"/r/{PROJECT}/{SHA}/assets/",
    f"/r/{PROJECT}/{OTHER_SHA}/index.html",       # known project, empty revision
    f"/r/{OTHER_PROJECT}/{SHA}/index.html",       # unknown project
    f"/r/{PROJECT}/{'c' * 40}/index.html",        # unknown sha
    f"/r/{PROJECT}/{'A' * 40}/index.html",        # sha must be lowercase hex
    f"/r/{PROJECT}/{SHA[:39]}/index.html",
    f"/r/prj-xyz/{SHA}/index.html",
    f"/r/{PROJECT}/{SHA}/missing.html",
    f"/r/{PROJECT}/{SHA}/run.py",                 # extension not allowlisted
    f"/r/{PROJECT}/{SHA}/.aetherworks/brief.json",  # dotfiles never served
    f"/r/{PROJECT}/{SHA}/../{SHA}/index.html",
    f"/r/{PROJECT}/{SHA}/../../../outside.html",
    f"/r/{PROJECT}/{SHA}/%2e%2e/%2e%2e/%2e%2e/outside.html",
    f"/r/{PROJECT}/{SHA}/..%2f..%2f..%2foutside.html",
    f"/r/{PROJECT}/{SHA}/index%2ehtml",
    f"/r/{PROJECT}/{SHA}//index.html",
    f"/r/{PROJECT}/{SHA}/assets\\logo.svg",
    f"/r/{PROJECT}/{SHA}/./index.html",
    "/learner-projects/" + PROJECT + "/index.html",
    "/../learner-projects/" + PROJECT + "/index.html",
    "/outside.html",
    "/r/" + PROJECT + "/" + SHA + "/index.html/",
])
def test_not_found(server, path):
    status, headers, body = request(server, "GET", path)
    assert status == 404, path
    assert b"UNSAVED" not in body and b"OUTSIDE" not in body
    assert_hardened(headers)


def test_absolute_form_request_target_404(server):
    reply = raw_request(server, b"GET http://evil.example/r/" + PROJECT.encode() + b"/"
                        + SHA.encode() + b"/index.html HTTP/1.0\r\n\r\n")
    assert reply.startswith((b"HTTP/1.0 404", b"HTTP/1.1 404"))


def test_malformed_request_still_hardened(server):
    reply = raw_request(server, b"GARBAGE\r\n\r\n")
    head = reply.split(b"\r\n\r\n", 1)[0].decode("latin-1")
    assert " 400 " in head.splitlines()[0]
    assert "Content-Security-Policy: " + EXPECTED_CSP in head
    assert "Set-Cookie" not in head


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="no symlink support")
def test_symlinks_not_followed(server, snapshots, tmp_path):
    rev = snapshots / PROJECT / SHA
    try:
        os.symlink(tmp_path / "outside.html", rev / "link.html")
        os.symlink(tmp_path / "learner-projects" / PROJECT, rev / "wc", target_is_directory=True)
    except OSError:
        pytest.skip("symlink creation not permitted on this host")
    for path in (f"/r/{PROJECT}/{SHA}/link.html", f"/r/{PROJECT}/{SHA}/wc/index.html"):
        status, headers, body = request(server, "GET", path)
        assert status == 404
        assert b"OUTSIDE" not in body and b"UNSAVED" not in body
        assert_hardened(headers)


def test_oversized_file_not_served(server, snapshots):
    big = snapshots / PROJECT / SHA / "big.js"
    big.write_bytes(b"/" * (preview_server.MAX_FILE_BYTES + 1))
    status, headers, _ = request(server, "GET", f"/r/{PROJECT}/{SHA}/big.js")
    assert status == 404
    assert_hardened(headers)


def test_server_header_does_not_leak_version(server):
    _, headers, _ = request(server, "GET", URL)
    server_hdr = {k.lower(): v for k, v in headers}.get("server", "")
    assert "Python" not in server_hdr


def test_module_makes_no_outbound_connections():
    source = (PREVIEW_DIR / "preview_server.py").read_text(encoding="utf-8")
    for needle in ("urllib.request", "http.client", "create_connection", "requests", ".connect("):
        assert needle not in source
    assert "Set-Cookie" not in source
