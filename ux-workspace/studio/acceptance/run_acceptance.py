"""Host-side wrapper for the slice-A acceptance (T-A01/T-A05). Stdlib only.

Run from the repository root:

    python ux-workspace/studio/acceptance/run_acceptance.py                 # Docker Desktop engine
    python ux-workspace/studio/acceptance/run_acceptance.py --engine linux-engine   # nested dind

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
import json
import os
import platform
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
          "aetherworks-studio/ingress:slice-a", "aetherworks-studio/acceptance:slice-a"]
HELPER_IMAGE = "python:3.12-slim"
# Runtime contract with T-A36/T-A39 (also in SELECTORS.md):
TOKEN_PATH_REVIEW = "/run/studio/control-secret/service-token"
CONTROL_USER = "studio-ctl"
WEBUI_USER = "hermes-webui"
PASSWORD_FILE = "webui-password.txt"        # in the webui-state volume
TOKEN_FILE = "service-token"                # in the control-secret volume
LOG_MARKERS = ("KI-2211", "ESC-PRIYA-001")
PHASE_TIMEOUT = 900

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

    def run(self, argv, *, env=None, stdin=None, timeout=300, check=False):
        cmd, full_env = self._wrap(list(argv), env or {})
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
    for image in IMAGES + [HELPER_IMAGE]:
        if engine.docker("image", "inspect", image).returncode == 0:
            continue
        if subprocess.run(["docker", "image", "inspect", image], capture_output=True,
                          check=False).returncode != 0:
            continue  # not prepared on the host either; reported as missing below
        save = subprocess.Popen(["docker", "save", image], stdout=subprocess.PIPE)
        load = subprocess.run(engine.outer + ["exec", "-T", "dind", "docker", "load"],
                              stdin=save.stdout, capture_output=True, cwd=REPO, check=False)
        save.stdout.close()
        if save.wait() != 0 or load.returncode != 0:
            raise RuntimeError(f"could not copy {image} into dind: {load.stderr.decode()[-300:]}")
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
    token = read_volume_file(engine, "control-secret", TOKEN_FILE)
    return {"log_bytes": len(logs),
            "password_known": bool(password), "password_in_logs": bool(password) and password in logs,
            "token_known": bool(token), "token_in_logs": bool(token) and token in logs,
            "body_markers_in_logs": [m for m in LOG_MARKERS if m in logs]}


def run_phase(engine: Engine, phase: str, started_at: float, results: Path) -> dict:
    t0 = time.time()
    if engine.docker("image", "inspect", IMAGES[-1]).returncode != 0:
        # compose run has no --no-build; refuse rather than let it build (or pull) here.
        return {"phase": phase, "returncode": 2, "seconds": 0.0, "log": None,
                "summary": f"not run: {IMAGES[-1]} missing (build it during preparation)"}
    # --no-deps: the stack is already up; without it Compose recreates the runner from the base
    # config and silently drops a test-only runner-mode override (step 14a).
    proc = engine.compose("--profile", "acceptance", "run", "--rm", "--no-deps", "--pull", "never",
                          "-e", f"STUDIO_UP_STARTED_AT={started_at}",
                          "-e", f"STUDIO_ACCEPTANCE_PHASE={phase}", "acceptance",
                          env={"STUDIO_UP_STARTED_AT": str(started_at)}, timeout=PHASE_TIMEOUT)
    out = proc.stdout.decode("utf-8", "replace") + proc.stderr.decode("utf-8", "replace")
    (results / f"pytest-{phase}.log").write_text(out, encoding="utf-8")
    tail = [ln for ln in out.splitlines() if ln.strip()][-1:] or [""]
    return {"phase": phase, "returncode": proc.returncode, "seconds": round(time.time() - t0, 1),
            "summary": tail[0][-300:], "log": rel(results / f"pytest-{phase}.log")}


def runner_mode(engine: Engine, mode: str | None) -> int:
    if mode:
        return engine.compose("up", "-d", "--no-deps", "--force-recreate", "--pull", "never",
                              "--no-build", "runner", files=[engine.runner_mode],
                              env={"STUDIO_TEST_FAKE_HERMES_MODE": mode}).returncode
    return engine.compose("up", "-d", "--no-deps", "--force-recreate", "--pull", "never",
                          "--no-build", "runner").returncode


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--engine", choices=["host", "linux-engine"], default="host")
    ap.add_argument("--phases", default="main,failure,interrupt,persistence")
    ap.add_argument("--down", action="store_true", help="compose down at the end (keeps volumes)")
    ap.add_argument("--down-volumes", action="store_true",
                    help="compose down -v at the end (deletes all Studio state volumes)")
    args = ap.parse_args(argv)
    if not shutil.which("docker"):
        print("docker not found on PATH")
        return 2
    engine = Engine(args.engine)
    results = engine.results
    results.mkdir(parents=True, exist_ok=True)
    for old in list(results.glob("*.json")) + list(results.glob("*.log")):
        old.unlink()
    result = {"engine": args.engine, "host_os": platform.platform(),
              "docker_server": text(subprocess.run(
                  ["docker", "version", "--format", "{{.Server.Version}}"],
                  capture_output=True, check=False)),
              "phases": [], "checks": {}}
    if args.engine == "linux-engine":
        result["linux_engine"] = prepare_linux_engine(engine)
        result["linux_engine"]["label"] = "Linux Docker Engine, nested in Docker Desktop's VM"
    missing = [i for i in IMAGES if engine.docker("image", "inspect", i).returncode != 0]
    result["missing_images"] = missing

    started_at = time.time()
    up = engine.compose("up", "-d", "--pull", "never", "--no-build",
                        env={"STUDIO_UP_STARTED_AT": str(started_at)})
    result.update({"up_started_at": started_at, "up_returncode": up.returncode,
                   "up_stderr_tail": up.stderr.decode("utf-8", "replace")[-400:]})
    result["ingress_listening"] = wait_for_ingress(engine) if up.returncode == 0 else False

    probe_res = probes(engine)
    (results / "probes.json").write_text(json.dumps(probe_res, indent=2), encoding="utf-8")
    host_checks = {"token_access": token_access(engine)}
    (results / "host-checks.json").write_text(json.dumps(host_checks, indent=2), encoding="utf-8")
    result["checks"].update(host_checks)

    phases = [p.strip() for p in args.phases.split(",") if p.strip()]
    if "main" in phases:
        result["phases"].append(run_phase(engine, "main", started_at, results))
    if "failure" in phases:
        result["checks"]["runner_mode_error_rc"] = runner_mode(engine, "error")
        result["phases"].append(run_phase(engine, "failure", started_at, results))
    if "interrupt" in phases:
        result["checks"]["runner_mode_sleep_rc"] = runner_mode(engine, "sleep")
        result["phases"].append(run_phase(engine, "interrupt-start", started_at, results))
        result["checks"]["runner_kill_rc"] = engine.compose("kill", "runner").returncode
        result["checks"]["runner_restart_rc"] = runner_mode(engine, None)
        result["phases"].append(run_phase(engine, "interrupt-check", started_at, results))
    elif "failure" in phases:
        runner_mode(engine, None)
    if "persistence" in phases:
        result["checks"]["stop_rc"] = engine.compose("stop").returncode
        result["checks"]["start_rc"] = engine.compose("start").returncode
        wait_for_ingress(engine)
        result["phases"].append(run_phase(engine, "persistence", started_at, results))

    result["checks"]["logs"] = scan_logs(engine)
    logs = result["checks"]["logs"]
    host_ok = (not missing and up.returncode == 0 and result["ingress_listening"]
               and not logs["password_in_logs"] and not logs["token_in_logs"]
               and not logs["body_markers_in_logs"] and logs["password_known"]
               and logs["token_known"])
    result["passed"] = host_ok and all(p["returncode"] == 0 for p in result["phases"])
    if args.down or args.down_volumes:
        result["down_rc"] = engine.compose("down", *(["-v"] if args.down_volumes else [])).returncode
        if args.engine == "linux-engine":
            subprocess.run(engine.outer + ["down"] + (["-v"] if args.down_volumes else []),
                           capture_output=True, cwd=REPO, check=False)
    (results / "result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(json.dumps({k: result[k] for k in ("engine", "passed", "missing_images", "up_returncode",
                                             "ingress_listening")}, indent=2))
    for p in result["phases"]:
        print(f"  phase {p['phase']:<16} rc={p['returncode']} {p['seconds']}s  {p['summary']}")
    print(f"Results: {rel(results / 'result.json')}")
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
