"""Review-container supervisor (T-A36/T-A39). Stdlib only; runs as root inside the container.

It prepares the ``webui-state`` volume once, then starts four processes in a fixed order, each
under its own UID, and waits for each one's ``/health`` before starting the next:

    1. Workshop Hub sidecar         127.0.0.1:8766   user studio-hub
    2. Workbench sidecar            127.0.0.1:8765   user studio-workbench (PersonaDesk DB, ro)
    3. Studio control sidecar       127.0.0.1:8767   user studio-ctl (upstream token reader)
    4. Hermes WebUI                 0.0.0.0:8787     user hermes-webui (ingress target)

Environment (T-B32a): each child gets only what it needs. The upstream URLs and per-callee
token files (``STUDIO_{RUNNER,PROJECTS,EVALUATOR}_{URL,TOKEN_FILE}``; contracts §9) reach the
control sidecar only; the token files themselves are ``volume.subpath`` mounts readable by the
``studio-ctl`` group and nobody else in this container. ``HERMES_WEBUI_CSP_FRAME_EXTRA`` reaches
WebUI only and may list only the IDE and preview origins (contracts §11); anything wider stops
the container instead of widening the frame policy.

It restarts nothing. If any child exits, or a start times out, it stops the others and exits
non-zero, so Compose shows the container as exited instead of a silently degraded stack.

First start (T-A39):
  * ``webui-password.txt`` at the volume root is generated once (``secrets.token_urlsafe``),
    owned by ``hermes-webui``, mode 0600. WebUI always runs with a password; the value reaches
    only the WebUI process environment and is never printed.
  * WebUI's token-v1 files (``sidecar-auth/<ext-id>.token``) are minted here, before WebUI
    starts, owned by ``hermes-webui`` with the matching sidecar's group and mode 0640. WebUI
    reads an existing well-formed token and never re-mints it, so each sidecar UID can read its
    own token and no other sidecar's. (WebUI's own mint would be 0600, unreadable by a sidecar
    running under a different UID.)
"""

from __future__ import annotations

import os
import secrets
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path("/opt/studio")
WEBUI_DIR = ROOT / "external" / "hermes-webui"
PYTHON = "/opt/webui-venv/bin/python"
STATE = Path("/var/lib/studio/webui-state")
WEBUI_STATE = STATE / "webui"
HERMES_HOME = STATE / "hermes-home"
WORKSPACE = STATE / "workspace"
TOKEN_DIR = WEBUI_STATE / "sidecar-auth"
PASSWORD_FILE = STATE / "webui-password.txt"
PERSONADESK_DB = "/var/lib/studio/personadesk-state/pd-priya.db"
PERSONA = "priya-raman-support"

USERS = {"hermes-webui": 10100, "studio-hub": 10101, "studio-workbench": 10102, "studio-ctl": 10103}
EXT_TOKENS = {"workshop-hub": "studio-hub", "personadesk": "studio-workbench",
              "aetherworks-studio": "studio-ctl"}
PASSTHROUGH = ("STUDIO_RELEASE_INVENTORY", "TZ")          # every child
CONTROL_PASSTHROUGH = ("STUDIO_RUNNER_URL", "STUDIO_RUNNER_TOKEN_FILE", "STUDIO_SERVICE_TOKEN_FILE",
                       "STUDIO_PROJECTS_URL", "STUDIO_PROJECTS_TOKEN_FILE",
                       "STUDIO_EVALUATOR_URL", "STUDIO_EVALUATOR_TOKEN_FILE",
                       "STUDIO_IDE_PROBE_URL", "STUDIO_PREVIEW_PROBE_URL")
FRAME_ENV = "HERMES_WEBUI_CSP_FRAME_EXTRA"
FRAME_ORIGINS = ("http://127.0.0.1:8789", "http://127.0.0.1:8790")   # IDE, preview (R12)


def log(msg: str) -> None:
    print(f"supervisor: {msg}", flush=True)


@dataclass
class Child:
    name: str
    user: str
    argv: list[str]
    port: int
    env: dict[str, str] = field(default_factory=dict)
    cwd: Path = ROOT
    start_timeout: float = 60.0
    passthrough: tuple[str, ...] = ()
    proc: subprocess.Popen | None = None


def base_env(user: str) -> dict[str, str]:
    env = {"PATH": "/opt/webui-venv/bin:/usr/local/bin:/usr/bin:/bin", "LANG": "C.UTF-8",
           "PYTHONUNBUFFERED": "1", "PYTHONDONTWRITEBYTECODE": "1", "HOME": "/nonexistent",
           "USER": user, "LOGNAME": user, "HERMES_WEBUI_STATE_DIR": str(WEBUI_STATE)}
    for key in PASSTHROUGH:
        if os.environ.get(key):
            env[key] = os.environ[key]
    return env


def frame_extra(value: str) -> str:
    """The WebUI frame-src extra list: a non-empty subset of ``FRAME_ORIGINS`` or ValueError."""
    sources = value.split()
    if not sources or any(src not in FRAME_ORIGINS for src in sources):
        raise ValueError(f"{FRAME_ENV} may list only {' '.join(FRAME_ORIGINS)}")
    return " ".join(sources)


def child_env(child: Child) -> dict[str, str]:
    env = base_env(child.user)
    for key in child.passthrough:
        if os.environ.get(key):
            env[key] = frame_extra(os.environ[key]) if key == FRAME_ENV else os.environ[key]
    env.update(child.env)
    return env


def _own(path: Path, uid: int, gid: int, mode: int) -> None:
    os.chown(path, uid, gid)
    os.chmod(path, mode)


def prepare_state() -> str:
    """Create the volume layout, the password and the token-v1 files. Returns the password."""
    os.umask(0o077)
    webui = USERS["hermes-webui"]
    STATE.mkdir(parents=True, exist_ok=True)
    _own(STATE, 0, 0, 0o711)
    for path, mode in ((WEBUI_STATE, 0o711), (TOKEN_DIR, 0o711), (HERMES_HOME, 0o700),
                       (WORKSPACE, 0o700)):
        path.mkdir(parents=True, exist_ok=True)
        _own(path, webui, webui, mode)

    password = ""
    if PASSWORD_FILE.is_file():
        password = PASSWORD_FILE.read_text(encoding="utf-8").strip()
    if not password:
        PASSWORD_FILE.unlink(missing_ok=True)
        password = secrets.token_urlsafe(18)
        fd = os.open(PASSWORD_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(password + "\n")
        log("generated the local WebUI password (read it with scripts/show_login.py)")
    _own(PASSWORD_FILE, webui, webui, 0o600)

    for ext_id, user in EXT_TOKENS.items():
        path = TOKEN_DIR / f"{ext_id}.token"
        token = path.read_text(encoding="utf-8").strip() if path.is_file() else ""
        if not (16 <= len(token) <= 256) or not all(c.isalnum() or c in "-_" for c in token):
            path.unlink(missing_ok=True)
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(secrets.token_urlsafe(32))
        _own(path, webui, USERS[user], 0o640)
    return password


def children(password: str) -> list[Child]:
    script = ROOT / "ux-workspace"
    py = [PYTHON, "-E", "-s", "-u"]
    return [
        Child("hub-sidecar", "studio-hub", py + [str(script / "hub" / "hub_sidecar.py"),
                                                  "--port", "8766"], 8766),
        Child("workbench-sidecar", "studio-workbench",
              py + [str(ROOT / "workshops" / "080-persona-portal" / "sidecar" /
                        "personadesk_sidecar.py"),
                    "--persona", PERSONA, "--state-db", PERSONADESK_DB, "--port", "8765"], 8765),
        Child("control-sidecar", "studio-ctl",
              py + [str(script / "studio" / "control" / "control_sidecar.py"), "--port", "8767"],
              8767, env={"STUDIO_PERSONADESK_DB": PERSONADESK_DB},
              passthrough=CONTROL_PASSTHROUGH),
        Child("webui", "hermes-webui", py + ["server.py"], 8787, cwd=WEBUI_DIR,
              start_timeout=120.0, passthrough=(FRAME_ENV,),
              env={"HERMES_HOME": str(HERMES_HOME), "HOME": str(HERMES_HOME),
                   "HERMES_WEBUI_DEFAULT_WORKSPACE": str(WORKSPACE),
                   "HERMES_WEBUI_PASSWORD": password,
                   "HERMES_WEBUI_HOST": "0.0.0.0", "HERMES_WEBUI_PORT": "8787",
                   "HERMES_WEBUI_EXTENSION_DIR": str(WEBUI_DIR / "extensions"),
                   "HERMES_WEBUI_EXTENSION_MANIFEST": "studio-manifest.json",
                   "HERMES_WEBUI_REHEARSAL_LOCK": "1"}),
    ]


def healthy(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=2) as resp:
            return resp.status == 200
    except (OSError, urllib.error.URLError):
        return False


class Supervisor:
    def __init__(self, procs: list[Child]) -> None:
        self.procs = procs
        self.stopping = False

    def start(self, child: Child) -> bool:
        uid = USERS[child.user]
        env = child_env(child)
        child.proc = subprocess.Popen(child.argv, cwd=child.cwd, env=env, user=uid, group=uid,
                                      extra_groups=[], umask=0o077, stdin=subprocess.DEVNULL)
        log(f"started {child.name} (pid {child.proc.pid}, user {child.user})")
        deadline = time.monotonic() + child.start_timeout
        while time.monotonic() < deadline and not self.stopping:
            if child.proc.poll() is not None:
                log(f"{child.name} exited during start (rc={child.proc.returncode})")
                return False
            if healthy(child.port):
                log(f"{child.name} healthy on :{child.port}")
                return True
            time.sleep(0.25)
        log(f"{child.name} did not become healthy within {child.start_timeout:.0f}s")
        return False

    def stop_all(self) -> None:
        live = [c for c in self.procs if c.proc and c.proc.poll() is None]
        for child in reversed(live):
            child.proc.terminate()
        deadline = time.monotonic() + 10
        for child in live:
            try:
                child.proc.wait(max(0.1, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                child.proc.kill()
                child.proc.wait()

    def on_signal(self, signum, _frame) -> None:
        self.stopping = True

    def run(self) -> int:
        signal.signal(signal.SIGTERM, self.on_signal)
        signal.signal(signal.SIGINT, self.on_signal)
        for child in self.procs:
            if self.stopping:
                break
            if not self.start(child):
                self.stop_all()
                return 1
        if not self.stopping:
            log("all services healthy")
        while not self.stopping:
            for child in self.procs:
                if child.proc and child.proc.poll() is not None:
                    log(f"{child.name} exited (rc={child.proc.returncode}); stopping the "
                        "container (nothing is restarted)")
                    self.stop_all()
                    return 1
            time.sleep(0.5)
        log("stopping on signal")
        self.stop_all()
        return 0


def main() -> int:
    if os.geteuid() != 0:
        log("must start as root to prepare the volume and drop to per-service users")
        return 2
    password = prepare_state()
    return Supervisor(children(password)).run()


if __name__ == "__main__":
    sys.exit(main())
