"""Host-side wrapper for the slice-A and slice-B acceptance (T-A01/T-A05, T-B02). Stdlib only.

Run from the repository root:

    python ux-workspace/studio/acceptance/run_acceptance.py                 # Docker Desktop engine
    python ux-workspace/studio/acceptance/run_acceptance.py --engine linux-engine   # nested dind
    python ux-workspace/studio/acceptance/run_acceptance.py --slice b       # slice B only
    python ux-workspace/studio/acceptance/run_acceptance.py --slice all     # A on the B stack, then B

``--slice a`` (the default) is the slice-A run described below, unchanged. ``--slice b`` runs the
slice-B phases (test_slice_b.py; host steps in ``run_slice_b``). ``--slice all`` runs the slice-A
phases first against the B stack (``STUDIO_STACK_SLICE=b``; their main phase is the SC-201
re-measure, B24), then the slice-B phases on the same volumes.

What it does, in order (never pulls or builds; images must already exist):
  1. records STUDIO_UP_STARTED_AT and runs ``compose up -d --pull never --no-build``;
  2. isolation probes: ``probe_egress.py`` piped into ``review`` and ``runner`` via
     ``compose exec``; published ports from ``compose ps``; every non-loopback IPv4 address of
     the engine's host must refuse 8787; a container on another network tries the port too,
     recorded as an observation only (quickstart 13, 16) -> probes.json;
  3. service-token access as the control-sidecar UID and as the WebUI UID (17) -> host-checks.json;
  4. acceptance phases (``compose --profile acceptance run --rm acceptance``): main; failure
     (runner override FAKE mode ``error``); interrupt (mode ``sleep``, then kill + restart the
     runner); persistence (``compose stop``/``start``);
  5. scans ``compose logs`` for the WebUI password, the service token and draft-body markers
     (booleans only; secrets never leave memory);
  6. writes ``result.json`` to the results directory (git-ignored ``ux-workspace/studio/.state``).

Exit code 0 only if every phase and host check passed. ``--down`` / ``--down-volumes`` tear the
stack down at the end (volumes only when explicitly asked).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
STUDIO = HERE.parent
REPO = STUDIO.parents[1]
COMPOSE = STUDIO / "compose.yaml"
RUNNER_MODE = HERE / "compose.runner-mode.yaml"
PROBE = HERE / "probe_egress.py"
PROJECT = "aetherworks-studio"
IMAGES = ["aetherworks-studio/runner:slice-a", "aetherworks-studio/review:slice-a",
          "aetherworks-studio/ingress:slice-a", "aetherworks-studio/projects:slice-b",
          "aetherworks-studio/ide:slice-b", "aetherworks-studio/preview:slice-b",
          "aetherworks-studio/evaluator:slice-b", "aetherworks-studio/acceptance:slice-a"]
HELPER_IMAGE = "python:3.12-slim"
# Pinned upstream images the stack runs directly (secret one-shots, Forgejo); prepare.py verifies
# and records their digests.
UPSTREAM_IMAGES = [
    "python:3.12.16-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016",
    ("codeberg.org/forgejo/forgejo:15.0.12-rootless"
     "@sha256:b670d7724274e1d5c7801b76017b7267e6e5432aa4fe8bed49f781d09476b9dd"),
]
# Runtime contract with T-A36/T-A39, migrated by T-B32a (contracts §9): the control sidecar's
# runner token is runner-secret/control/inbound-token-control, mounted in review (subpath
# "control", read-only) at /run/studio/runner-secret.
TOKEN_PATH_REVIEW = "/run/studio/runner-secret/inbound-token-control"
CONTROL_USER = "studio-ctl"
WEBUI_USER = "hermes-webui"
PASSWORD_FILE = "webui-password.txt"        # in the webui-state volume
TOKEN_VOLUME = "runner-secret"
TOKEN_FILE = "control/inbound-token-control"  # in the runner-secret volume
LOG_MARKERS = ("KI-2211", "ESC-PRIYA-001")
PHASE_TIMEOUT = 900
SLICES = {"a": ("a",), "b": ("b",), "all": ("a", "b")}

OTHER_NETWORK_PROBE = r"""
import json, socket
out = []
for host in ("host.docker.internal", "gateway.docker.internal", "172.17.0.1"):
    try:
        with socket.create_connection((host, 8787), timeout=3):
            out.append({"target": host, "reached": True})
    except OSError as exc:
        out.append({"target": host, "reached": False, "detail": type(exc).__name__})
print(json.dumps({"attempts": out, "reached": any(a["reached"] for a in out)}))
"""

# Linux-engine variant of the step-16 host check: runs with --network host inside dind, lists
# the host's local IPv4 addresses from /proc/net/fib_trie and connects to each on 8787.
LAN_PROBE_LINUX = r"""
import json, socket
addrs, prev = set(), None
for line in open("/proc/net/fib_trie"):
    line = line.strip()
    if line.startswith("/32 host LOCAL") and prev:
        addrs.add(prev)
    parts = line.split()
    prev = parts[1] if len(parts) == 2 and parts[0] in ("|--", "+--") else None
out = []
for addr in sorted(a for a in addrs if not a.startswith("127.")):
    try:
        socket.create_connection((addr, 8787), timeout=2).close()
        out.append({"target": addr, "reached": True})
    except OSError as exc:
        out.append({"target": addr, "reached": False, "detail": type(exc).__name__})
print(json.dumps(out))
"""

WAIT_PORT = r"""
import socket, sys, time
deadline = time.time() + float(sys.argv[1])
while time.time() < deadline:
    try:
        socket.create_connection(("127.0.0.1", 8787), timeout=2).close(); print("up"); break
    except OSError:
        time.sleep(0.5)
else:
    print("down")
"""


def rel(path: Path) -> str:
    return path.relative_to(REPO).as_posix()


class Engine:
    """Runs docker / docker compose either on this host or inside the dind service."""

    def __init__(self, kind: str):
        self.kind = kind
        if kind == "host":
            self.results = STUDIO / ".state" / "acceptance"
            self.results_in_engine = None
            self.compose_file, self.runner_mode = str(COMPOSE), str(RUNNER_MODE)
        else:
            self.results = STUDIO / ".state" / "acceptance-linux-engine"
            self.results_in_engine = "/results-out"
            self.compose_file = "/studio/compose.yaml"
            self.runner_mode = "/studio/acceptance/compose.runner-mode.yaml"
        # Separate outer project, so dind volumes never mix with the host-engine stack.
        self.outer = ["docker", "compose", "-f", str(COMPOSE), "-p", PROJECT + "-linux-engine",
                      "--profile", "linux-engine"]

    def _wrap(self, argv: list[str], env: dict[str, str]) -> tuple[list[str], dict[str, str]]:
        if self.kind == "host":
            return argv, dict(os.environ, **env)
        flags = []
        for k, v in env.items():
            flags += ["-e", f"{k}={v}"]
        return self.outer + ["exec", "-T"] + flags + ["dind"] + argv, dict(os.environ)

    def run(self, argv, *, env=None, stdin=None, timeout=300, check=False, relay=None):
        cmd, full_env = self._wrap(list(argv), env or {})
        if relay is not None:  # a pytest phase that may ask for operator-side Forgejo reads
            proc = relay.run(cmd, full_env, timeout)
        else:
            proc = subprocess.run(cmd, env=full_env, input=stdin, capture_output=True,
                                  timeout=timeout, cwd=REPO, check=False)
        if check and proc.returncode != 0:
            raise RuntimeError(f"{' '.join(argv[:6])}... failed: {proc.stderr.decode()[-400:]}")
        return proc

    def compose(self, *args, files=None, env=None, **kw):
        argv = ["docker", "compose", "-f", self.compose_file]
        for extra in files or []:
            argv += ["-f", extra]
        argv += ["-p", PROJECT, *args]
        env = dict(env or {})
        if self.results_in_engine:
            env.setdefault("STUDIO_RESULTS_HOST_DIR", self.results_in_engine)
        return self.run(argv, env=env, **kw)

    def docker(self, *args, **kw):
        return self.run(["docker", *args], **kw)


def text(proc) -> str:
    return proc.stdout.decode("utf-8", "replace").strip()


def prepare_linux_engine(engine: Engine) -> dict:
    """Start dind and copy the prepared images into it (no registry access)."""
    engine.results.mkdir(parents=True, exist_ok=True)
    up = subprocess.run(engine.outer + ["up", "-d", "--pull", "never", "--no-build", "dind"],
                        capture_output=True, cwd=REPO, check=False)
    if up.returncode != 0:
        raise RuntimeError(f"dind did not start: {up.stderr.decode()[-400:]}")
    deadline = time.time() + 90
    while engine.docker("info", timeout=30).returncode != 0:
        if time.time() > deadline:
            raise RuntimeError("inner Docker engine did not become ready")
        time.sleep(2)
    engine.run(["chmod", "0777", "/results-out"], check=True)
    copied = []
    for image in IMAGES + UPSTREAM_IMAGES + [HELPER_IMAGE]:
        host = subprocess.run(["docker", "image", "inspect", "--format", "{{.Id}}", image],
                              capture_output=True, check=False)
        if host.returncode != 0:
            continue  # not prepared on the host either; reported as missing below
        inner = engine.docker("image", "inspect", "--format", "{{.Id}}", image)
        # dind-data outlives runs: a same-tag image from an older release must be replaced
        if inner.returncode == 0 and text(inner) == text(host):
            continue
        # `docker save name:tag@digest` exports the image without a name; save the tag (which
        # must already be the pinned digest on the host) and check the pin resolves in dind.
        name, _, digest = image.partition("@")
        if digest and text(host) != digest:
            raise RuntimeError(f"{name} on the host is {text(host)}, not the pinned {digest}")
        save = subprocess.Popen(["docker", "save", name], stdout=subprocess.PIPE)
        load = subprocess.run(engine.outer + ["exec", "-T", "dind", "docker", "load"],
                              stdin=save.stdout, capture_output=True, cwd=REPO, check=False)
        save.stdout.close()
        if save.wait() != 0 or load.returncode != 0:
            raise RuntimeError(f"could not copy {image} into dind: {load.stderr.decode()[-300:]}")
        if digest and engine.docker("image", "inspect", image).returncode != 0:
            raise RuntimeError(f"{image} does not resolve in dind after loading {name}")
        copied.append(image)
    info = text(engine.docker("version", "--format", "{{.Server.Version}}"))
    return {"inner_engine_version": info, "images_copied": copied}


def wait_for_ingress(engine: Engine, seconds: int = 90) -> bool:
    cid = text(engine.compose("ps", "-q", "ingress"))
    if not cid:
        return False
    proc = engine.docker("run", "--rm", "--pull", "never", "--network", f"container:{cid}",
                         HELPER_IMAGE, "python", "-I", "-c", WAIT_PORT, str(seconds),
                         timeout=seconds + 60)
    return text(proc) == "up"


def probe(engine: Engine, service: str, mode: str) -> dict:
    proc = engine.compose("exec", "-T", service, "python", "-I", "-", mode,
                          stdin=PROBE.read_bytes(), timeout=120)
    try:
        return json.loads(text(proc).splitlines()[-1])
    except (ValueError, IndexError):
        return {"error": "probe did not run", "returncode": proc.returncode,
                "stderr": proc.stderr.decode("utf-8", "replace")[-300:]}


def published(engine: Engine) -> tuple[list[str], dict]:
    proc = engine.compose("ps", "--format", "json")
    rows = []
    for line in text(proc).splitlines():
        line = line.strip()
        if line.startswith("["):
            rows.extend(json.loads(line))
        elif line:
            rows.append(json.loads(line))
    services, bindings = set(), {}
    for row in rows:
        for pub in row.get("Publishers") or []:
            if pub.get("PublishedPort"):
                services.add(row["Service"])
                bindings.setdefault(row["Service"], set()).add(
                    f"{pub.get('URL')}:{pub['PublishedPort']}")
    port = text(engine.compose("port", "ingress", "8787")).splitlines()
    return sorted(services), {"bindings": sorted(set(port)),
                              "ps": {k: sorted(v) for k, v in bindings.items()}}


def probes(engine: Engine) -> dict:
    services, port = published(engine)
    other = engine.docker("run", "--rm", "--pull", "never", "--network", "bridge",
                          "--add-host", "host.docker.internal:host-gateway",
                          HELPER_IMAGE, "python", "-I", "-c", OTHER_NETWORK_PROBE, timeout=120)
    try:
        other_res = json.loads(text(other).splitlines()[-1])
    except (ValueError, IndexError):
        other_res = {"error": "probe did not run", "reached": None}
    # Step 16 (lead decision): from the engine's host, every non-loopback IPv4 address of that
    # host must REFUSE a connection on 8787. Reaching the port from another container network
    # (e.g. host.docker.internal, Docker Desktop's proxy to host loopback) is an observation.
    if engine.kind == "host":
        lan = lan_attempts(host_ipv4_addresses())
    else:  # the Linux engine's host is the dind container: probe from its network namespace
        proc = engine.docker("run", "--rm", "--pull", "never", "--network", "host",
                             HELPER_IMAGE, "python", "-I", "-c", LAN_PROBE_LINUX, timeout=120)
        try:
            lan = json.loads(text(proc).splitlines()[-1])
        except (ValueError, IndexError):
            lan = []
    return {
        "host_lan": {"attempts": lan, "reached": any(a["reached"] for a in lan),
                     "all_refused": bool(lan) and all(
                         a.get("detail") == "ConnectionRefusedError" for a in lan)},
        "review": {"egress": probe(engine, "review", "egress"),
                   "sidecar-noauth": probe(engine, "review", "sidecar-noauth")},
        "runner": {"egress": probe(engine, "runner", "egress")},
        "published_services": services,
        "published_port": port,
        "other_network": other_res,  # observation only (step 16), never a verdict
    }


def host_ipv4_addresses() -> list[str]:
    """Non-loopback IPv4 addresses of this host (stdlib: hostname lookups)."""
    addrs: set[str] = set()
    try:
        addrs.update(socket.gethostbyname_ex(socket.gethostname())[2])
    except OSError:
        pass
    try:
        addrs.update(info[4][0] for info in socket.getaddrinfo(
            socket.gethostname(), None, socket.AF_INET))
    except OSError:
        pass
    return sorted(a for a in addrs if not a.startswith("127."))


def lan_attempts(addrs: list[str]) -> list[dict]:
    out = []
    for addr in addrs:
        try:
            socket.create_connection((addr, 8787), timeout=2).close()
            out.append({"target": addr, "reached": True})
        except OSError as exc:
            out.append({"target": addr, "reached": False, "detail": type(exc).__name__})
    return out


def token_access(engine: Engine) -> dict:
    def as_user(user):
        proc = engine.compose("exec", "-T", "-u", user, "review", "cat", TOKEN_PATH_REVIEW)
        err = proc.stderr.decode("utf-8", "replace")
        return proc.returncode, bool(proc.stdout.strip()), err
    rc_ctl, has_ctl, err_ctl = as_user(CONTROL_USER)
    rc_web, _, err_web = as_user(WEBUI_USER)
    return {"control_uid_can_read": rc_ctl == 0 and has_ctl,
            "webui_uid_denied": rc_web != 0 and "permission denied" in err_web.lower(),
            "control_error": err_ctl.strip()[-200:], "webui_error": err_web.strip()[-200:]}


def read_volume_file(engine: Engine, volume: str, name: str) -> str:
    proc = engine.docker("run", "--rm", "--pull", "never", "--network", "none",
                         "-v", f"{PROJECT}_{volume}:/v:ro", HELPER_IMAGE, "cat", f"/v/{name}")
    return text(proc) if proc.returncode == 0 else ""


def scan_logs(engine: Engine) -> dict:
    logs = engine.compose("logs", "--no-color", timeout=120).stdout.decode("utf-8", "replace")
    password = read_volume_file(engine, "webui-state", PASSWORD_FILE)
    token = read_volume_file(engine, TOKEN_VOLUME, TOKEN_FILE)
    return {"log_bytes": len(logs),
            "password_known": bool(password), "password_in_logs": bool(password) and password in logs,
            "token_known": bool(token), "token_in_logs": bool(token) and token in logs,
            "body_markers_in_logs": [m for m in LOG_MARKERS if m in logs]}


# --------------------------------------------------------------------------- Forgejo ground truth
# The slice-B test needs Forgejo state (org repos, branch heads, file bytes, users) that the
# learner cannot read: HTTP basic auth is off in Forgejo, and learner authority is exactly what
# is under test. These reads are OPERATOR-side and read-only: while a phase runs, the test drops
# <results>/forge-rpc/<id>.req.json and this wrapper answers <id>.resp.json from
# `docker compose exec -T forgejo` (git on the bare repositories, `forgejo admin user list`).
# Every read is logged to forge-reads.json, labelled as operator-side.

FORGE_RPC_DIR = "forge-rpc"
FORGE_RPC_ID_RE = re.compile(r"^[0-9a-f]{32}$")
FORGE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
FORGE_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,199}$")
FORGE_PATH_RE = re.compile(r"^[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+)*$")
FORGE_READER = "operator: docker compose exec -T forgejo (read-only git / forgejo CLI)"
# key -> exact Forgejo log text (ForgeTruth.log_has); allowlisted, never a test-supplied pattern
FORGE_LOG_LINES = {
    "repo_limit": "CreateRepository: user has reached maximum limit of repositories [limit: 0]",
}
FORGE_READ_SH = r"""
set -u
root=/var/lib/gitea/git/repositories
op="$1"; shift
case "$op" in
  repos)
    [ -d "$root/$1" ] || exit 0
    for d in "$root/$1"/*.git; do [ -d "$d" ] && basename "$d" .git; done ;;
  head)
    g="$root/$1/$2.git"
    [ -d "$g" ] || { echo MISSING; exit 0; }
    git --git-dir="$g" rev-parse --verify -q "refs/heads/$3^{commit}" || echo MISSING ;;
  raw)
    g="$root/$1/$2.git"
    [ -d "$g" ] || { echo MISSING; exit 0; }
    if git --git-dir="$g" cat-file -e "$3:$4" 2>/dev/null; then
      git --git-dir="$g" cat-file blob "$3:$4" | base64 | tr -d '
'; echo
    else echo MISSING; fi ;;
  exists)
    if [ -d "$root/$1/$2.git" ]; then echo yes; else echo no; fi ;;
  users)
    forgejo -c "$GITEA_APP_INI" admin user list | awk 'NR>1 {print $2}' ;;
  *) exit 2 ;;
esac
"""
FORGE_OPS = {"repos": ("name",), "head": ("name", "name", "ref"),
             "raw": ("name", "name", "ref", "path"), "exists": ("name", "name"), "users": (),
             "log": ("log",)}


def forge_read(engine: Engine, op: str, args: list, started_at: float):
    """One validated operator-side read; returns the value or raises ValueError."""
    kinds = FORGE_OPS.get(op)
    if kinds is None or not isinstance(args, list) or len(args) != len(kinds):
        raise ValueError(f"unknown read {op!r}")
    checks = {"name": FORGE_NAME_RE, "ref": FORGE_REF_RE, "path": FORGE_PATH_RE}
    for kind, arg in zip(kinds, args):
        if not isinstance(arg, str) or (kind == "log" and arg not in FORGE_LOG_LINES) or (
                kind != "log" and (not checks[kind].match(arg) or ".." in arg)):
            raise ValueError(f"rejected argument for {op}")
    if op == "log":
        proc = engine.compose("logs", "--no-color", "--since", str(int(started_at)), "forgejo",
                              timeout=120)
        return FORGE_LOG_LINES[args[0]] in proc.stdout.decode("utf-8", "replace")
    # Forgejo stores owners and repositories lower-cased on disk.
    argv = [a.lower() if k == "name" else a for k, a in zip(kinds, args)]
    proc = engine.compose("exec", "-T", "forgejo", "sh", "-c", FORGE_READ_SH, "sh", op, *argv,
                          timeout=60)
    if proc.returncode != 0:
        raise ValueError(f"forgejo exec rc={proc.returncode}: "
                         f"{proc.stderr.decode('utf-8', 'replace')[-200:]}")
    out = text(proc)
    if op in ("repos", "users"):
        return [ln.strip() for ln in out.splitlines() if ln.strip()]
    if op == "exists":
        return out == "yes"
    return None if out in ("", "MISSING") else out


class ForgeRelay:
    """Runs one pytest phase and answers its operator-side Forgejo reads meanwhile."""

    def __init__(self, engine: Engine, results: Path, started_at: float, phase: str):
        self.engine, self.started_at, self.phase = engine, started_at, phase
        self.dir = results / FORGE_RPC_DIR
        self.log_path = results / "forge-reads.json"
        self.dir.mkdir(parents=True, exist_ok=True)
        for stale in self.dir.iterdir():
            stale.unlink()

    def serve(self) -> None:
        reads = []
        for req in sorted(self.dir.glob("*.req.json")):
            rid = req.name[:-len(".req.json")]
            if not FORGE_RPC_ID_RE.match(rid):
                req.unlink()
                continue
            body: dict = {}
            try:
                loaded = json.loads(req.read_text(encoding="utf-8"))
                body = loaded if isinstance(loaded, dict) else {}
                value = forge_read(self.engine, body.get("op"), body.get("args"), self.started_at)
                resp = {"ok": True, "value": value}
            except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
                resp = {"ok": False, "error": str(exc)[:300]}
            tmp = self.dir / f"{rid}.resp.tmp"
            tmp.write_text(json.dumps(resp), encoding="utf-8")
            os.replace(tmp, self.dir / f"{rid}.resp.json")
            req.unlink()
            reads.append({"phase": self.phase, "op": body.get("op"), "args": body.get("args"),
                          "ok": resp["ok"], "reader": FORGE_READER})
        if reads:
            old = json.loads(self.log_path.read_text(encoding="utf-8")) \
                if self.log_path.is_file() else []
            self.log_path.write_text(json.dumps(old + reads, indent=1), encoding="utf-8")

    def run(self, cmd: list[str], env: dict, timeout: float):
        import tempfile
        with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
            proc = subprocess.Popen(cmd, env=env, stdout=out, stderr=err,
                                    stdin=subprocess.DEVNULL, cwd=REPO)
            deadline = time.monotonic() + timeout
            while proc.poll() is None:
                if time.monotonic() > deadline:
                    proc.kill()
                    proc.wait()
                    raise subprocess.TimeoutExpired(cmd, timeout)
                self.serve()
                time.sleep(0.2)
            self.serve()
            out.seek(0)
            err.seek(0)
            return subprocess.CompletedProcess(cmd, proc.returncode, out.read(), err.read())


def run_phase(engine: Engine, phase: str, started_at: float, results: Path, *,
              test_file: str | None = None, env: dict | None = None,
              secret_env: dict | None = None, label: str | None = None) -> dict:
    """One pytest phase in the acceptance container. ``test_file`` overrides the image's
    entrypoint (which runs test_slice_a.py); ``secret_env`` values are passed by NAME only
    (``-e NAME``), so they never appear on a command line or on disk."""
    t0 = time.time()
    label = label or phase
    if engine.docker("image", "inspect", IMAGES[-1]).returncode != 0:
        # compose run has no --no-build; refuse rather than let it build (or pull) here.
        return {"phase": label, "returncode": 2, "seconds": 0.0, "log": None,
                "summary": f"not run: {IMAGES[-1]} missing (build it during preparation)"}
    # --no-deps: the stack is already up; without it Compose recreates the runner from the base
    # config and silently drops a test-only runner-mode override (step 14a).
    argv = ["--profile", "acceptance", "run", "--rm", "--no-deps", "--pull", "never",
            "-e", f"STUDIO_UP_STARTED_AT={started_at}", "-e", f"STUDIO_ACCEPTANCE_PHASE={phase}"]
    for key, value in (env or {}).items():
        argv += ["-e", f"{key}={value}"]
    for key in secret_env or {}:
        argv += ["-e", key]
    if test_file:
        argv += ["--entrypoint", "python3", "acceptance",
                 "-m", "pytest", "-p", "no:cacheprovider", "-rA", test_file]
    else:
        argv.append("acceptance")
    relay = ForgeRelay(engine, results, started_at, label)
    proc = engine.compose(*argv, env={"STUDIO_UP_STARTED_AT": str(started_at),
                                      **(secret_env or {})}, timeout=PHASE_TIMEOUT, relay=relay)
    out = proc.stdout.decode("utf-8", "replace") + proc.stderr.decode("utf-8", "replace")
    (results / f"pytest-{label}.log").write_text(out, encoding="utf-8")
    tail = [ln for ln in out.splitlines() if ln.strip()][-1:] or [""]
    return {"phase": label, "returncode": proc.returncode, "seconds": round(time.time() - t0, 1),
            "summary": tail[0][-300:], "log": rel(results / f"pytest-{label}.log")}


def runner_mode(engine: Engine, mode: str | None) -> int:
    if mode:
        return engine.compose("up", "-d", "--no-deps", "--force-recreate", "--pull", "never",
                              "--no-build", "runner", files=[engine.runner_mode],
                              env={"STUDIO_TEST_FAKE_HERMES_MODE": mode}).returncode
    return engine.compose("up", "-d", "--no-deps", "--force-recreate", "--pull", "never",
                          "--no-build", "runner").returncode


# =========================================================================== slice B (T-B02)
# Runtime assumptions (SELECTORS.md "Runtime contract used by the slice-B harness"); each is an
# open question for the owning service task until its real image exists.
B_TEST = "test_slice_b.py"
B_PHASES = "main,invalid,persistence,tamper,stop,lifecycle,degraded,final"
B_SERVICES = ("forgejo", "projects", "ide", "preview", "evaluator")
DEGRADED_SERVICES = ("ide", "evaluator", "forgejo")
IDE_WORKTREES = "/workspace"                               # learner-projects in ide (T-B19)
FORGE_SECRET_IN_PROJECTS = "/run/studio/forge-secret"      # forge-secret in projects (T-B32)
FORGE_LEARNER_PASSWORD = "learner-password"                # in forge-secret (T-B11)
FORGE_PROJECTS_TOKEN = "projects-token"                    # in forge-secret (contracts §9)
IDE_PASSWORD = "password"                                  # in ide-state (T-B19)
HOOK_MARKER = "/tmp/aetherworks-hook-ran"
PROJECT_ID_RE = re.compile(r"^prj-[0-9a-f]{12}$")
SAFE_SEGMENT_RE = re.compile(r"^[A-Za-z0-9:_-]{1,128}$")
STORED_RUN_DIR = REPO / "workshops" / "070-agent-evals-vally"
FORGE_SETTINGS_KEYS = (
    "security.install_lock", "server.offline_mode", "service.disable_registration",
    "service.require_signin_view", "server.disable_ssh", "repository.disable_migrations",
    "mirror.enabled", "packages.enabled", "actions.enabled", "federation.enabled",
    "openid.enable_openid_signin", "openid.enable_openid_signup", "cron.update_checker.enabled",
    "mailer.enabled", "api.enable_swagger", "webhook.allowed_host_list")
SECRET_VOLUMES = ("runner-secret", "projects-secret", "evaluator-secret", "forge-secret")
# service -> {secret volume: writable?}; exactly these (contracts §9, data-model "Volumes B–D").
EXPECTED_SECRET_MOUNTS = {
    "review": {"runner-secret": False, "projects-secret": False, "evaluator-secret": False},
    "runner": {"runner-secret": True},
    "projects": {"projects-secret": True, "forge-secret": False, "evaluator-secret": False},
    "evaluator": {"evaluator-secret": True, "runner-secret": False, "projects-secret": False},
    "forgejo": {"forge-secret": True},
    "ide": {}, "preview": {}, "ingress": {},
}
_ALL = set(EXPECTED_SECRET_MOUNTS)
NEVER_MOUNTED = {
    "learner-projects": _ALL - {"ide", "projects"},
    "revision-snapshots": _ALL - {"projects", "preview", "evaluator"},
    "run-exports": _ALL - {"runner", "evaluator"},
    "evaluation-state": _ALL - {"evaluator"},
    "forgejo-data": _ALL - {"forgejo"},
    "project-state": _ALL - {"projects"},
    "project-git": _ALL - {"projects"},
    "ide-state": _ALL - {"ide"},
}
READ_ONLY = {("preview", "revision-snapshots"), ("evaluator", "revision-snapshots"),
             ("evaluator", "run-exports")}
EVALUATOR_SPAWN_MARKERS = ("fake_hermes", "hermes chat", "hermes_cli", "spawn hermes")

INVALID_SCRIPT = (
    'set -e; cd "$1"; ln -s /etc/passwd linked-secret; '
    "printf 'x\\n' > notes-outside-allowlist.txt; mkdir -p .git/hooks; "
    "printf '#!/bin/sh\\ntouch " + HOOK_MARKER + " 2>/dev/null\\ntouch \"$(pwd)/HOOK_RAN\" "
    "2>/dev/null\\n' > .git/hooks/post-commit; chmod +x .git/hooks/post-commit")
CLEANUP_SCRIPT = 'cd "$1" && rm -rf linked-secret notes-outside-allowlist.txt .git HOOK_RAN'
EXISTS_SCRIPT = 'if [ -e "$1" ] || [ -L "$1" ]; then echo present; else echo absent; fi'

# Small files at a volume's root and one directory level down (the per-caller token
# directories <callee>-secret/<caller>/, contracts §9); keys are relative paths.
VOLUME_FILES = r"""
import json, os, sys
out = {}
for name in sorted(os.listdir("/v")):
    path = os.path.join("/v", name)
    entries = [(name, path)]
    if os.path.isdir(path) and not os.path.islink(path):
        entries = [(name + "/" + sub, os.path.join(path, sub)) for sub in sorted(os.listdir(path))]
    for rel, full in entries:
        if os.path.isfile(full) and not os.path.islink(full) and os.path.getsize(full) <= 4096:
            with open(full, encoding="utf-8", errors="replace") as fh:
                out[rel] = fh.read().strip()
print(json.dumps(out))
"""

TAMPER_EXPORT = r"""
import json, sys
path = sys.argv[1]
with open(path, encoding="utf-8") as fh:
    data = json.load(fh)
if isinstance(data.get("body"), str):
    data["body"] += " [tampered by acceptance]"
else:
    data["tampered_by_acceptance"] = True
with open(path, "w", encoding="utf-8") as fh:
    fh.write(json.dumps(data))
print("ok")
"""

NULL_TRACE = r"""
import sqlite3, sys
conn = sqlite3.connect(sys.argv[1])
n = conn.execute("UPDATE jobs SET tool_calls = NULL WHERE job_id = ?", (sys.argv[2],)).rowcount
conn.commit()
conn.close()
print(n)
"""

SERVICE_CALLS = r"""
import http.client, json, sys
out = []
for case in json.loads(sys.argv[1]):
    try:
        with open(case["token_file"], encoding="utf-8") as fh:
            token = fh.read().strip()
    except OSError as exc:
        out.append(dict(case, status="token_unreadable:" + type(exc).__name__))
        continue
    headers = {case.get("header", "X-Studio-Service-Token"):
               case.get("prefix", "") + token, "Content-Type": "application/json"}
    try:
        conn = http.client.HTTPConnection(case["host"], case["port"], timeout=5)
        conn.request(case["method"], case["path"],
                     body=b"{}" if case["method"] == "POST" else None, headers=headers)
        resp = conn.getresponse()
        body = resp.read()
        status = resp.status
        if case.get("want_json_key"):
            try:
                status = {"status": status,
                          case["want_json_key"]: json.loads(body).get(case["want_json_key"])}
            except ValueError:
                pass
    except OSError as exc:
        status = type(exc).__name__
    out.append({k: v for k, v in case.items() if k != "token_file"} | {"status": status})
print(json.dumps(out))
"""

TOKEN_SCOPE_CASES = {  # caller netns -> (mounted secret volumes, cases)
    "evaluator": (("runner-secret", "projects-secret"), [
        {"name": "evaluator token on runner POST /v1/runs", "expect": 403, "method": "POST",
         "host": "runner", "port": 8780, "path": "/v1/runs",
         "token_file": "/s/runner-secret/evaluator/inbound-token-evaluator"},
        {"name": "evaluator token on runner GET /v1/runs/<unknown> (in scope)", "expect": 404,
         "method": "GET", "host": "runner", "port": 8780, "path": "/v1/runs/run-000000000000",
         "token_file": "/s/runner-secret/evaluator/inbound-token-evaluator"},
        {"name": "evaluator token on projects POST /v1/projects", "expect": 403, "method": "POST",
         "host": "projects", "port": 8781, "path": "/v1/projects",
         "token_file": "/s/projects-secret/evaluator/inbound-token-evaluator"},
    ]),
    "projects": (("evaluator-secret",), [
        {"name": "projects token on evaluator POST /v1/checks", "expect": 403, "method": "POST",
         "host": "evaluator", "port": 8782, "path": "/v1/checks",
         "token_file": "/s/evaluator-secret/projects/inbound-token-projects"},
    ]),
}


def container_id(engine: Engine, service: str) -> str:
    return text(engine.compose("ps", "-q", service))


def netns_python(engine: Engine, service: str, script: str, args=(), volumes=()) -> dict | list:
    """Run a stdlib probe in ``service``'s network namespace from the helper image, so images
    without Python (Forgejo, code-server) are probed the same way as the others."""
    cid = container_id(engine, service)
    if not cid:
        return {"error": f"{service} not running"}
    argv = ["run", "--rm", "-i", "--pull", "never", "--network", f"container:{cid}"]
    for vol in volumes:
        argv += ["-v", f"{PROJECT}_{vol}:/s/{vol}:ro"]
    argv += [HELPER_IMAGE, "python", "-I", "-", *args]
    proc = engine.docker(*argv, stdin=script.encode(), timeout=120)
    try:
        return json.loads(text(proc).splitlines()[-1])
    except (ValueError, IndexError):
        return {"error": "probe did not run", "returncode": proc.returncode,
                "stderr": proc.stderr.decode("utf-8", "replace")[-300:]}


def volume_files(engine: Engine, volume: str) -> dict:
    """Small files at a volume's root, read in memory only (for log scans and env secrets)."""
    proc = engine.docker("run", "--rm", "-i", "--pull", "never", "--network", "none",
                         "-v", f"{PROJECT}_{volume}:/v:ro", HELPER_IMAGE, "python", "-I", "-",
                         stdin=VOLUME_FILES.encode(), timeout=60)
    try:
        return json.loads(text(proc).splitlines()[-1]) if proc.returncode == 0 else {}
    except (ValueError, IndexError):
        return {}


def b_secret_env(engine: Engine) -> dict:
    env = {}
    forge = volume_files(engine, "forge-secret").get(FORGE_LEARNER_PASSWORD, "")
    ide = volume_files(engine, "ide-state").get(IDE_PASSWORD, "")
    if forge:
        env["STUDIO_FORGE_LEARNER_PASSWORD"] = forge
    if ide:
        env["STUDIO_IDE_PASSWORD"] = ide
    return env


def forgejo_settings(engine: Engine) -> dict:
    """Allowlisted app.ini keys of the RUNNING Forgejo (B3). Secrets never leave memory."""
    import configparser
    proc = engine.compose("exec", "-T", "forgejo", "sh", "-c",
                          'cat "${GITEA_APP_INI:-/var/lib/gitea/custom/conf/app.ini}"',
                          timeout=60)
    if proc.returncode != 0:
        return {"read": False, "error": proc.stderr.decode("utf-8", "replace")[-300:]}
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        parser.read_string("[__root__]\n" + proc.stdout.decode("utf-8", "replace"))
    except configparser.Error as exc:
        return {"read": False, "error": f"app.ini not parseable: {type(exc).__name__}"}
    values = {}
    for section in parser.sections():
        for key, value in parser.items(section):
            name = f"{section.lower()}.{key.lower()}"
            if name in FORGE_SETTINGS_KEYS:
                values[name] = value.strip().strip('"').lower()
    return {"read": True, "values": values}


def stored_run_hashes() -> dict:
    """evals/30-stored-run/HASHES (sha256 of LF-normalized bytes, paths relative to the
    Workshop 7 root) still matches the files on disk (B16)."""
    hashes = STORED_RUN_DIR / "evals" / "30-stored-run" / "HASHES"
    if not hashes.is_file():
        return {"ok": False, "error": f"{rel(hashes)} missing"}
    count, bad = 0, []
    for line in hashes.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        digest, _, name = line.partition(" ")
        path = STORED_RUN_DIR / name.strip().lstrip("*")
        count += 1
        if not path.is_file():
            bad.append(f"{name.strip()} (missing)")
            continue
        data = path.read_bytes().replace(b"\r\n", b"\n")
        if hashlib.sha256(data).hexdigest() != digest:
            bad.append(name.strip())
    return {"ok": count > 0 and not bad, "files": count, "mismatch": bad}


def ide_sh(engine: Engine, script: str, arg: str, service: str = "ide"):
    return engine.compose("exec", "-T", service, "sh", "-c", script, "sh", arg, timeout=60)


def inject_invalid(engine: Engine, project_id: str) -> dict:
    if not PROJECT_ID_RE.match(project_id or ""):
        return {"rc": None, "error": "b-main recorded no Copy A"}
    proc = ide_sh(engine, INVALID_SCRIPT, f"{IDE_WORKTREES}/{project_id}")
    return {"rc": proc.returncode, "stderr": proc.stderr.decode("utf-8", "replace")[-300:]}


def hook_marker(engine: Engine, project_id: str) -> dict:
    if not PROJECT_ID_RE.match(project_id or ""):
        return {"checked": False}
    projects = text(ide_sh(engine, EXISTS_SCRIPT, HOOK_MARKER, service="projects"))
    tree = text(ide_sh(engine, EXISTS_SCRIPT, f"{IDE_WORKTREES}/{project_id}/HOOK_RAN"))
    checked = projects in ("present", "absent") and tree in ("present", "absent")
    return {"checked": checked, "present": "present" in (projects, tree),
            "projects": projects, "work_tree": tree}


def tamper(engine: Engine, state: dict) -> dict:
    out = {"export_rc": None, "tool_calls_rc": None}
    run1, digest, job2 = state.get("b_run1"), state.get("b_run1_hash"), state.get("b_run2_job")
    if all(SAFE_SEGMENT_RE.match(v or "") for v in (run1, digest)):
        proc = engine.docker("run", "--rm", "-i", "--pull", "never", "--network", "none",
                             "-v", f"{PROJECT}_run-exports:/v", HELPER_IMAGE, "python", "-I",
                             "-", f"/v/{run1}/{digest.removeprefix('sha256:')}.json", stdin=TAMPER_EXPORT.encode())
        out["export_rc"] = 0 if text(proc) == "ok" else proc.returncode or 1
    if SAFE_SEGMENT_RE.match(job2 or ""):
        engine.compose("stop", "runner")
        proc = engine.docker("run", "--rm", "-i", "--pull", "never", "--network", "none",
                             "-v", f"{PROJECT}_personadesk-state:/v", HELPER_IMAGE, "python",
                             "-I", "-", "/v/pd-priya.db", job2, stdin=NULL_TRACE.encode())
        out["tool_calls_rc"] = 0 if text(proc) == "1" else proc.returncode or 1
        out["runner_up_rc"] = engine.compose("up", "-d", "--no-deps", "--wait", "--pull", "never",
                                             "--no-build", "runner", timeout=300).returncode
    return out


def mounts(engine: Engine) -> dict:
    found, problems = {}, []
    for svc, expected in EXPECTED_SECRET_MOUNTS.items():
        cid = container_id(engine, svc)
        if not cid:
            problems.append(f"{svc}: not running")
            continue
        try:
            info = json.loads(text(engine.docker("inspect", cid)) or "[]")[0]
        except (ValueError, IndexError):
            problems.append(f"{svc}: docker inspect failed")
            continue
        vols = {m["Name"][len(PROJECT) + 1:]: bool(m.get("RW")) for m in info.get("Mounts") or []
                if m.get("Type") == "volume" and m.get("Name", "").startswith(PROJECT + "_")}
        found[svc] = vols
        secrets = {k: v for k, v in vols.items() if k in SECRET_VOLUMES}
        if secrets != expected:
            problems.append(f"{svc}: secret mounts {secrets} != {expected}")
        for vol, never in NEVER_MOUNTED.items():
            if svc in never and vol in vols:
                problems.append(f"{svc}: must never mount {vol}")
        for owner, vol in READ_ONLY:
            if owner == svc and vols.get(vol) is not False:
                problems.append(f"{svc}: {vol} must be mounted read-only")
    return {"ok": not problems, "problems": problems, "mounts": found}


def token_scope(engine: Engine) -> list:
    out = []
    for caller, (vols, cases) in TOKEN_SCOPE_CASES.items():
        res = netns_python(engine, caller, SERVICE_CALLS, [json.dumps(cases)], vols)
        out += res if isinstance(res, list) else [dict(res, caller=caller, expect="ran")]
    return out


def forge_authority(engine: Engine) -> dict:
    listing = engine.compose("exec", "-T", "projects", "sh", "-c", 'ls -1 "$1"', "sh",
                             FORGE_SECRET_IN_PROJECTS, timeout=60)
    names = text(listing).splitlines() if listing.returncode == 0 else []
    case = [{"name": "projects token /api/v1/user", "method": "GET", "host": "forgejo",
             "port": 3000, "path": "/api/v1/user", "header": "Authorization", "prefix": "token ",
             "token_file": f"/s/forge-secret/{FORGE_PROJECTS_TOKEN}", "want_json_key": "is_admin"}]
    res = netns_python(engine, "projects", SERVICE_CALLS, [json.dumps(case)], ("forge-secret",))
    status = res[0]["status"] if isinstance(res, list) and res else res
    return {"listed": listing.returncode == 0, "files": names,
            "admin_files": [n for n in names if "admin" in n.lower()],
            "projects_token_is_admin": status.get("is_admin") if isinstance(status, dict) else None,
            "user_call": status}


def ide_flags(engine: Engine) -> dict:
    cid = container_id(engine, "ide")
    if not cid:
        return {"error": "ide not running"}
    try:
        info = json.loads(text(engine.docker("inspect", cid)) or "[]")[0]
    except (ValueError, IndexError):
        return {"error": "docker inspect failed"}
    cmd = " ".join([info.get("Path") or ""] + (info.get("Args") or []))
    return {"disable_proxy": "--disable-proxy" in cmd,
            "workspace_trust_disabled": "--disable-workspace-trust" in cmd}


def b_probes(engine: Engine) -> dict:
    probe = PROBE.read_text(encoding="utf-8")
    _, port = published(engine)
    return {
        "egress": {svc: netns_python(engine, svc, probe, ["egress"]) for svc in B_SERVICES},
        "ide_reach": netns_python(engine, "ide", probe, ["reach", "forgejo:3000", "runner:8780",
                                                          "projects:8781", "evaluator:8782"]),
        "published_ports": port["ps"],
    }


def scan_logs_b(engine: Engine) -> dict:
    logs = engine.compose("logs", "--no-color", timeout=120).stdout.decode("utf-8", "replace")
    evaluator = engine.compose("logs", "--no-color", "evaluator",
                               timeout=120).stdout.decode("utf-8", "replace").lower()
    secrets = {}
    for volume in ("webui-state", "forge-secret", "ide-state", "runner-secret", "projects-secret",
                   "evaluator-secret"):
        for name, value in volume_files(engine, volume).items():
            if len(value) >= 12 and ("password" in name or "token" in name):
                secrets[f"{volume}/{name}"] = value
    return {"log_bytes": len(logs), "secrets_known": sorted(secrets),
            "secrets_in_logs": sorted(k for k, v in secrets.items() if v in logs),
            "body_markers_in_logs": [m for m in LOG_MARKERS if m in logs],
            "evaluator_spawn_markers": [m for m in EVALUATOR_SPAWN_MARKERS if m in evaluator]}


def load_results_state(results: Path) -> dict:
    path = results / "state.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def run_slice_b(engine: Engine, started_at: float, results: Path, phases: list[str]) -> tuple:
    """Slice-B phases in order, with the host steps between them (see test_slice_b.py)."""
    hb: dict = {}
    out: list = []

    def save():
        (results / "host-checks-b.json").write_text(json.dumps(hb, indent=2), encoding="utf-8")

    secrets = b_secret_env(engine)
    hb["secret_env"] = sorted(secrets)  # names only

    def phase(name: str, **kw) -> None:
        save()
        out.append(run_phase(engine, f"b-{name}", started_at, results, test_file=B_TEST,
                             secret_env=secrets, **kw))

    (results / "forgejo-settings.json").write_text(
        json.dumps(forgejo_settings(engine), indent=2), encoding="utf-8")
    hb["stored_run_hashes"] = stored_run_hashes()
    if "main" in phases:
        phase("main")
    copy_a = load_results_state(results).get("b_copy_a", "")
    if "invalid" in phases:
        hb["invalid_injected"] = inject_invalid(engine, copy_a)
        phase("invalid")
        hb["hook_marker"] = hook_marker(engine, copy_a)
        cleanup = ide_sh(engine, CLEANUP_SCRIPT, f"{IDE_WORKTREES}/{copy_a}") \
            if PROJECT_ID_RE.match(copy_a or "") else None
        hb["invalid_cleanup_rc"] = cleanup.returncode if cleanup else None
    if "persistence" in phases:
        hb["stop_rc"] = engine.compose("stop").returncode
        hb["start_rc"] = engine.compose("start").returncode
        wait_for_ingress(engine)
        phase("persistence")
    if "tamper" in phases:
        hb["tamper"] = tamper(engine, load_results_state(results))
        phase("tamper")
    if "stop" in phases:
        hb["runner_mode_sleep_rc"] = runner_mode(engine, "sleep")
        phase("stop")
        hb["runner_mode_normal_rc"] = runner_mode(engine, None)
    if "lifecycle" in phases:
        phase("lifecycle")
    if "degraded" in phases:
        for svc in DEGRADED_SERVICES:
            hb[f"degraded_{svc}_stop_rc"] = engine.compose("stop", svc).returncode
            phase("degraded", env={"STUDIO_STOPPED_SERVICE": svc}, label=f"b-degraded-{svc}")
            hb[f"degraded_{svc}_start_rc"] = engine.compose(
                "up", "-d", "--no-deps", "--wait", "--pull", "never", "--no-build", svc,
                timeout=300).returncode
    if "final" in phases:
        probes_b = b_probes(engine)
        (results / "probes-b.json").write_text(json.dumps(probes_b, indent=2), encoding="utf-8")
        hb["mounts"] = mounts(engine)
        hb["token_scope"] = token_scope(engine)
        hb["forge_authority"] = forge_authority(engine)
        hb["ide_flags"] = ide_flags(engine)
        deleted = load_results_state(results).get("b_deleted", "")
        if PROJECT_ID_RE.match(deleted or ""):
            hb["deleted_worktree"] = {"present": text(ide_sh(
                engine, EXISTS_SCRIPT, f"{IDE_WORKTREES}/{deleted}")) != "absent"}
        hb["logs"] = scan_logs_b(engine)
        phase("final")
    save()
    return out, hb


def write_slice_a_summary(results: Path, phases: list[dict]) -> None:
    """B24: the slice-A main phase on the B stack is the SC-201 re-measure."""
    main = next((p for p in phases if p["phase"] == "main"), None)
    summary = {"stack": "b", "main_rc": main["returncode"] if main else None,
               "elapsed_s": load_results_state(results).get("elapsed_s")}
    (results / "slice-a-summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--engine", choices=["host", "linux-engine"], default="host")
    ap.add_argument("--slice", choices=sorted(SLICES), default="a",
                    help="a (default, unchanged), b, or all (A on the B stack, then B)")
    ap.add_argument("--phases", default="main,failure,interrupt,persistence",
                    help="slice-A phases")
    ap.add_argument("--b-phases", default=B_PHASES, help="slice-B phases")
    ap.add_argument("--down", action="store_true", help="compose down at the end (keeps volumes)")
    ap.add_argument("--down-volumes", action="store_true",
                    help="compose down -v at the end (deletes all Studio state volumes)")
    args = ap.parse_args(argv)
    slices = SLICES[args.slice]
    if not shutil.which("docker"):
        print("docker not found on PATH")
        return 2
    engine = Engine(args.engine)
    results = engine.results
    results.mkdir(parents=True, exist_ok=True)
    for old in list(results.glob("*.json")) + list(results.glob("*.log")):
        old.unlink()
    result = {"engine": args.engine, "slice": args.slice, "host_os": platform.platform(),
              "docker_server": text(subprocess.run(
                  ["docker", "version", "--format", "{{.Server.Version}}"],
                  capture_output=True, check=False)),
              "phases": [], "checks": {}}
    if args.engine == "linux-engine":
        result["linux_engine"] = prepare_linux_engine(engine)
        result["linux_engine"]["label"] = "Linux Docker Engine, nested in Docker Desktop's VM"
    # The compose stack is the slice-B stack: its upstream pins are needed for every slice.
    needed = IMAGES + UPSTREAM_IMAGES + [HELPER_IMAGE]
    missing = [i for i in needed if engine.docker("image", "inspect", i).returncode != 0]
    result["missing_images"] = missing

    started_at = time.time()
    up = engine.compose("up", "-d", "--pull", "never", "--no-build",
                        env={"STUDIO_UP_STARTED_AT": str(started_at)})
    result.update({"up_started_at": started_at, "up_returncode": up.returncode,
                   "up_stderr_tail": up.stderr.decode("utf-8", "replace")[-400:]})
    result["ingress_listening"] = wait_for_ingress(engine) if up.returncode == 0 else False
    host_ok = not missing and up.returncode == 0 and result["ingress_listening"]

    if "a" in slices:
        # On the B stack the slice-A test relaxes only its slice-A-state assertions.
        stack = {"STUDIO_STACK_SLICE": "b"} if "b" in slices else None
        probe_res = probes(engine)
        (results / "probes.json").write_text(json.dumps(probe_res, indent=2), encoding="utf-8")
        host_checks = {"token_access": token_access(engine)}
        (results / "host-checks.json").write_text(json.dumps(host_checks, indent=2),
                                                  encoding="utf-8")
        result["checks"].update(host_checks)

        phases = [p.strip() for p in args.phases.split(",") if p.strip()]
        if "main" in phases:
            result["phases"].append(run_phase(engine, "main", started_at, results, env=stack))
        if "failure" in phases:
            result["checks"]["runner_mode_error_rc"] = runner_mode(engine, "error")
            result["phases"].append(run_phase(engine, "failure", started_at, results, env=stack))
        if "interrupt" in phases:
            result["checks"]["runner_mode_sleep_rc"] = runner_mode(engine, "sleep")
            result["phases"].append(run_phase(engine, "interrupt-start", started_at, results,
                                              env=stack))
            result["checks"]["runner_kill_rc"] = engine.compose("kill", "runner").returncode
            result["checks"]["runner_restart_rc"] = runner_mode(engine, None)
            result["phases"].append(run_phase(engine, "interrupt-check", started_at, results,
                                              env=stack))
        elif "failure" in phases:
            runner_mode(engine, None)
        if "persistence" in phases:
            result["checks"]["stop_rc"] = engine.compose("stop").returncode
            result["checks"]["start_rc"] = engine.compose("start").returncode
            wait_for_ingress(engine)
            result["phases"].append(run_phase(engine, "persistence", started_at, results,
                                              env=stack))
        if "b" in slices:
            write_slice_a_summary(results, result["phases"])

        result["checks"]["logs"] = scan_logs(engine)
        logs = result["checks"]["logs"]
        host_ok = (host_ok and not logs["password_in_logs"] and not logs["token_in_logs"]
                   and not logs["body_markers_in_logs"] and logs["password_known"]
                   and logs["token_known"])

    if "b" in slices:
        b_phases = [p.strip() for p in args.b_phases.split(",") if p.strip()]
        b_out, b_checks = run_slice_b(engine, started_at, results, b_phases)
        result["phases"] += b_out
        result["checks"]["slice_b"] = {k: v for k, v in b_checks.items() if k != "logs"}
        logs_b = b_checks.get("logs") or {}
        if "final" in b_phases:
            host_ok = (host_ok and not logs_b.get("secrets_in_logs")
                       and not logs_b.get("body_markers_in_logs"))
    result["passed"] = host_ok and all(p["returncode"] == 0 for p in result["phases"])
    if args.down or args.down_volumes:
        result["down_rc"] = engine.compose("down", *(["-v"] if args.down_volumes else [])).returncode
        if args.engine == "linux-engine":
            subprocess.run(engine.outer + ["down"] + (["-v"] if args.down_volumes else []),
                           capture_output=True, cwd=REPO, check=False)
    (results / "result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(json.dumps({k: result[k] for k in ("engine", "slice", "passed", "missing_images",
                                             "up_returncode", "ingress_listening")}, indent=2))
    for p in result["phases"]:
        print(f"  phase {p['phase']:<16} rc={p['returncode']} {p['seconds']}s  {p['summary']}")
    print(f"Results: {rel(results / 'result.json')}")
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
