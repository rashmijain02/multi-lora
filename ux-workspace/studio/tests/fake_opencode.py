"""A fake ``opencode`` executable for the proposal tests (no network beyond loopback).

Implements only the OpenCode 2.3.2 ``serve`` surface the supervisor uses, with the shapes
recorded from the real 2.3.2 binary (``GET /openapi.json`` of ``opencode serve``):

    opencode --version                       -> "opencode v2.3.2-fake"  (truthfully not 2.3.2)
    opencode serve --hostname H --port P     HTTP Basic auth  opencode:$OPENCODE_SERVER_PASSWORD
      GET  /api/info                         {version, pid, urls, paths}
      POST /api/session                      {location:{directory}, model:{id, providerID}, title?}
                                             -> {data: Session.Info}
      POST /api/session/<id>/prompt          {text} -> {data: {id, type:"user", ...}}
      GET  /api/session/<id>                 {data: {..., outcome?, time:{created, busy?, idle?}}}
      POST /api/session/<id>/interrupt       {interrupted: bool}

The "agent" is a script chosen by a marker in the prompt text, ``[[fake:<scenario>]]``:

    edit-heading (default)  one model call through the configured provider, then changes the
                            review heading in index.html
    outside                 as edit-heading, and also writes notes.txt, a .git/config entry and
                            (bypassing the read-only mode, like a misbehaving agent)
                            .aetherworks/brief.json
    noop                    one model call, no file change
    hang                    one model call, then waits until interrupted
    fail                    the session ends with outcome "failed" without a model call

The model call is ``POST <baseURL>/chat/completions`` with ``Authorization: Bearer
$<provider env>`` taken from ``$OPENCODE_CONFIG`` -- the same route the real binary takes -- plus
``X-Fake-Cwd`` / ``X-Fake-Location`` headers so the tests can check the process confinement.
A non-2xx answer ends the session with outcome ``failed`` (no fallback).
"""

from __future__ import annotations

import base64
import hmac
import http.client
import json
import os
import re
import secrets
import stat
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

VERSION = "2.3.2-fake"
SESSIONS: dict[str, dict] = {}
LOCK = threading.Lock()


def _config() -> dict:
    return json.loads(Path(os.environ["OPENCODE_CONFIG"]).read_text(encoding="utf-8"))


def _model_call(session: dict) -> bool:
    config = _config()
    provider_id = session["model"]["providerID"]
    provider = config["providers"][provider_id]
    base = urlsplit(provider["settings"]["baseURL"])
    token = os.environ.get(provider["env"][0], "")
    body = json.dumps({"model": session["model"]["id"], "stream": False,
                       "messages": [{"role": "system", "content": "fake agent system prompt"},
                                    {"role": "user", "content": "fake"}]}).encode()
    try:
        conn = http.client.HTTPConnection(base.hostname, base.port or 80, timeout=10)
        conn.request("POST", base.path.rstrip("/") + "/chat/completions", body=body, headers={
            "Authorization": f"Bearer {token}", "Content-Type": "application/json",
            "X-Fake-Cwd": os.getcwd(), "X-Fake-Location": session["location"]["directory"],
            "X-Fake-Pid": str(os.getpid())})
        status = conn.getresponse().status
        conn.close()
    except OSError:
        return False
    return 200 <= status < 300


def _edit_heading(root: Path) -> None:
    index = root / "index.html"
    text = index.read_text(encoding="utf-8")
    index.write_text(re.sub(r'(<h1 id="review-heading">)[^<]*(</h1>)', r"\1Agent heading\2", text),
                     encoding="utf-8", newline="\n")


def _agent(session: dict, text: str) -> None:
    match = re.search(r"\[\[fake:([a-z-]+)\]\]", text)
    scenario = match.group(1) if match else "edit-heading"
    root = Path(session["location"]["directory"])
    session["time"]["busy"] = time.time() * 1000
    outcome = "succeeded"
    if scenario == "fail" or not _model_call(session):
        outcome = "failed"
    elif scenario == "hang":
        while not session["interrupt"].wait(0.05):
            pass
        outcome = "interrupted"
    elif scenario in ("edit-heading", "outside"):
        _edit_heading(root)
        session["tokens"] = {"input": 10, "output": 5}
        if scenario == "outside":
            (root / "notes.txt").write_text("not allowlisted\n", encoding="utf-8")
            (root / ".git").mkdir(exist_ok=True)
            (root / ".git" / "config").write_text("[core]\n", encoding="utf-8")
            brief = root / ".aetherworks" / "brief.json"
            os.chmod(brief.parent, stat.S_IRWXU | stat.S_IRWXG)
            os.chmod(brief, stat.S_IWRITE | stat.S_IREAD)
            brief.write_text('{"brief": "rewritten by the agent"}\n', encoding="utf-8")
    session["outcome"] = outcome
    session["time"]["idle"] = time.time() * 1000 + 1


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_args) -> None:
        pass

    def _send(self, status: int, payload: object) -> None:
        raw = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _authorized(self) -> bool:
        expected = "Basic " + base64.b64encode(
            f"opencode:{os.environ['OPENCODE_SERVER_PASSWORD']}".encode()).decode()
        return hmac.compare_digest(self.headers.get("Authorization", ""), expected)

    def _body(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(length) or b"{}") if length else {}

    def do_GET(self) -> None:
        if not self._authorized():
            self._send(401, {"_tag": "UnauthorizedError", "message": "Authentication required"})
            return
        if self.path == "/api/info":
            self._send(200, {"version": VERSION, "pid": os.getpid(),
                             "urls": ["http://{}:{}".format(*self.server.server_address[:2])],
                             "paths": {"tmp": "/tmp/opencode"}})
            return
        match = re.fullmatch(r"/api/session/(ses_[A-Za-z0-9]+)", self.path)
        session = SESSIONS.get(match.group(1)) if match else None
        if session is None:
            self._send(404, {"_tag": "SessionNotFoundError"})
            return
        data = {k: v for k, v in session.items() if k not in ("interrupt",)}
        if data.get("outcome") is None:
            data.pop("outcome", None)
        self._send(200, {"data": data})

    def do_POST(self) -> None:
        if not self._authorized():
            self._send(401, {"_tag": "UnauthorizedError", "message": "Authentication required"})
            return
        body = self._body()
        if self.path == "/api/session":
            location = (body.get("location") or {}).get("directory", "")
            if not location or Path(location).resolve() != Path.cwd().resolve():
                self._send(400, {"_tag": "InvalidRequestError", "message": "location"})
                return
            sid = "ses_" + secrets.token_hex(8)
            with LOCK:
                SESSIONS[sid] = {"id": sid, "projectID": "fake", "model": body["model"],
                                 "cost": 0, "tokens": {"input": 0, "output": 0},
                                 "time": {"created": time.time() * 1000},
                                 "location": {"directory": location}, "outcome": None,
                                 "interrupt": threading.Event()}
            self._send(200, {"data": {k: v for k, v in SESSIONS[sid].items()
                                      if k not in ("interrupt", "outcome")}})
            return
        match = re.fullmatch(r"/api/session/(ses_[A-Za-z0-9]+)/(prompt|interrupt)", self.path)
        session = SESSIONS.get(match.group(1)) if match else None
        if session is None:
            self._send(404, {"_tag": "SessionNotFoundError"})
            return
        if match.group(2) == "interrupt":
            busy = session["outcome"] is None and "busy" in session["time"]
            session["interrupt"].set()
            self._send(200, {"interrupted": busy})
            return
        threading.Thread(target=_agent, args=(session, str(body.get("text", ""))),
                         daemon=True).start()
        self._send(200, {"data": {"id": "msg_" + secrets.token_hex(8), "type": "user",
                                  "sessionID": session["id"], "delivery": "steer"}})


def main(argv: list[str]) -> int:
    if argv[:1] in (["--version"], ["-v"]):
        print(f"opencode v{VERSION}")
        return 0
    if argv[:1] != ["serve"]:
        print("fake opencode: only --version and serve", file=sys.stderr)
        return 2
    args = dict(zip(argv[1::2], argv[2::2], strict=False))
    server = ThreadingHTTPServer((args["--hostname"], int(args["--port"])), Handler)
    server.daemon_threads = True
    server.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
