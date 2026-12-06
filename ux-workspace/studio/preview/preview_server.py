"""AetherWorks Studio preview server (contracts §11, research R12/R15).

Serves only files of saved, immutable revision snapshots that the projects service exported to
the ``revision-snapshots`` volume (mounted read-only here):

    GET|HEAD /r/<project_id>/<sha>/<file>  ->  <root>/<project_id>/<sha>/<file>

Rules:
- GET and HEAD only; every other method is 405.
- The path is matched against a strict pattern before any filesystem access. Percent-encoding,
  dot segments, dotfiles, empty segments and backslashes never match; unknown project or
  revision, directories (no listing), symlinks, non-allowlisted extensions and files over the
  size cap are 404.
- Every response, errors included, carries the sandbox CSP below (no ``allow-same-origin``, so
  preview content gets an opaque origin without ``document.cookie``), ``nosniff``,
  ``no-referrer`` and ``no-store``.
- Request headers are never read (so the browser's cookies are ignored) and no cookie is ever
  issued. The server makes no outbound connections and needs no network beyond the ingress.

Stdlib only. Run: ``python -I preview_server.py`` (env ``STUDIO_PREVIEW_ROOT`` optional).
"""

from __future__ import annotations

import os
import re
import stat
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

DEFAULT_ROOT = "/var/lib/studio/revision-snapshots"
LISTEN_HOST = "0.0.0.0"  # inside the container; reachable only through the ingress
LISTEN_PORT = 8790
MAX_FILE_BYTES = 256 * 1024  # same per-file cap the projects service enforces at save

CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "connect-src 'none'; form-action 'none'; frame-ancestors http://127.0.0.1:8787; "
    "sandbox allow-scripts"
)
SECURITY_HEADERS = (
    ("Content-Security-Policy", CSP),
    ("X-Content-Type-Options", "nosniff"),
    ("Referrer-Policy", "no-referrer"),
    ("Cache-Control", "no-store"),
)

_SEGMENT = r"[A-Za-z0-9][A-Za-z0-9_-]*(?:\.[A-Za-z0-9_-]+)*"
PATH_RE = re.compile(
    r"^/r/(?P<project>prj-[0-9a-f]{12})/(?P<sha>[0-9a-f]{40})/"
    rf"(?P<file>{_SEGMENT}(?:/{_SEGMENT}){{0,3}})$"
)
CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".htm": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".json": "application/json",
    ".txt": "text/plain; charset=utf-8",
    ".md": "text/plain; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".ico": "image/x-icon",
}
EXTENSIONLESS = {"LICENSE": "text/plain; charset=utf-8", "NOTICE": "text/plain; charset=utf-8"}
_SAFE_LOG = re.compile(r"[^A-Za-z0-9/._-]")


def content_type(name: str) -> str | None:
    if name in EXTENSIONLESS:
        return EXTENSIONLESS[name]
    return CONTENT_TYPES.get(os.path.splitext(name)[1].lower())


def resolve(root: Path, raw_path: str) -> bytes | None:
    """Return the bytes of the snapshot file for ``raw_path`` or None (-> 404)."""
    path = raw_path.split("?", 1)[0].split("#", 1)[0]
    match = PATH_RE.match(path)
    if not match:
        return None
    parts = [match["project"], match["sha"], *match["file"].split("/")]
    ctype = content_type(parts[-1])
    if ctype is None:
        return None
    current = root
    for index, part in enumerate(parts):
        current = current / part
        try:
            info = os.lstat(current)
        except OSError:
            return None
        last = index == len(parts) - 1
        if stat.S_ISLNK(info.st_mode):
            return None
        if not last and not stat.S_ISDIR(info.st_mode):
            return None
        if last and (not stat.S_ISREG(info.st_mode) or info.st_size > MAX_FILE_BYTES):
            return None
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(current, flags)
    except OSError:
        return None
    with os.fdopen(fd, "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            return None
        data = handle.read(MAX_FILE_BYTES + 1)
    return data if len(data) <= MAX_FILE_BYTES else None


class PreviewHandler(BaseHTTPRequestHandler):
    server_version = "aetherworks-preview"
    sys_version = ""
    timeout = 15
    root: Path = Path(DEFAULT_ROOT)

    def version_string(self) -> str:
        return self.server_version

    def end_headers(self) -> None:
        for name, value in SECURITY_HEADERS:
            self.send_header(name, value)
        super().end_headers()

    def send_error(self, code, message=None, explain=None):
        # Malformed request lines leave the version at HTTP/0.9, which would suppress the
        # status line and every header; answer them as HTTP/1.0 so the CSP is always sent.
        if getattr(self, "request_version", "HTTP/0.9") == "HTTP/0.9":
            self.request_version = "HTTP/1.0"
        self._reply(code, b"", "text/plain; charset=utf-8")

    def _reply(self, code: int, body: bytes, ctype: str, extra=()) -> None:
        self.close_connection = True
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for name, value in extra:
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD" and body:
            self.wfile.write(body)

    def _serve(self) -> None:
        data = resolve(self.root, self.path)
        if data is None:
            self._reply(404, b"not found\n", "text/plain; charset=utf-8")
            return
        name = self.path.split("?", 1)[0].rsplit("/", 1)[-1]
        self._reply(200, data, content_type(name) or "application/octet-stream")

    do_GET = _serve
    do_HEAD = _serve

    def _method_not_allowed(self) -> None:
        self._reply(405, b"method not allowed\n", "text/plain; charset=utf-8",
                    (("Allow", "GET, HEAD"),))

    def __getattr__(self, name: str):
        # BaseHTTPRequestHandler looks up do_<METHOD>; every method but GET/HEAD is 405.
        if name.startswith("do_"):
            return self._method_not_allowed
        raise AttributeError(name)

    def log_message(self, format, *args):
        # Method, sanitized path and status only; never headers.
        method = getattr(self, "command", None) or "-"
        line = _SAFE_LOG.sub("?", f"{method} {(getattr(self, 'path', None) or '-')[:200]}")
        status = args[1] if len(args) > 1 else "-"
        sys.stderr.write(f"preview: {line} {status}\n")


def make_server(root: Path | str, host: str = LISTEN_HOST, port: int = LISTEN_PORT):
    handler = type("BoundPreviewHandler", (PreviewHandler,), {"root": Path(root)})
    httpd = ThreadingHTTPServer((host, port), handler)
    httpd.daemon_threads = True
    return httpd


def main() -> int:
    root = Path(os.environ.get("STUDIO_PREVIEW_ROOT", DEFAULT_ROOT))
    httpd = make_server(root)
    print(f"preview: serving snapshots on :{LISTEN_PORT}", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:  # pragma: no cover
        pass
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
