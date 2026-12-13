"""Offline preflight for AetherWorks Studio slices A and B (T-A38, T-B33). Stdlib only.

Run from the repository root before starting the stack (no network needed):

    python ux-workspace/studio/scripts/preflight.py

Checks, each printed as ``ok`` / ``FAIL`` with a repair line:
  * Docker CLI present, engine reachable, Linux containers, engine >= 26 and Compose >= 2.26
    (``volume.subpath`` mounts for the per-caller service tokens);
  * free disk on this host (repository drive) and inside Docker's VM;
  * host ports 127.0.0.1:8787-8790 free (or held by this Studio's own ingress);
  * release inventory present and valid (slice B: starter commit, evaluator record);
  * every required image present locally, with the image id recorded in the inventory; the
    pinned upstream images the stack runs directly (Python base for the secret one-shots,
    Forgejo, dind) present by ``tag@digest`` with the recorded id; build-only bases are listed
    but not required;
  * the offline wheelhouse present, every wheel's sha256 equal to the inventory;
  * slice B: the sources the images were built from are unchanged (Workshop 7 lockfile, the
    hash-locked ``evals/30-stored-run`` list, the ``review-panel`` starter tree).

It never pulls, builds, starts the stack or contacts a network. The only container it may start
is a throw-away ``--network none --pull never`` probe of Docker's free disk. Exit 0 only if
every check passed.
"""

from __future__ import annotations

import base64
import hashlib
import json
import shutil
import socket
import subprocess
import sys
from pathlib import Path

STUDIO = Path(__file__).resolve().parents[1]
REPO = STUDIO.parents[1]
STATE = STUDIO / ".state"
INVENTORY = STATE / "release" / "inventory.json"
WHEELS = STATE / "wheelhouse"
PREPARE = "python ux-workspace/studio/scripts/prepare.py --slice b"
PORTS = (8787, 8788, 8789, 8790)   # Studio, Forgejo, IDE, preview (one ingress, loopback)
MIN_ENGINE = (26, 0)          # healthcheck start_interval (25), volume subpath mounts (26)
MIN_COMPOSE = (2, 26)
# Upstream images a start uses directly (the rest are build-only bases).
RUNTIME_BASES = ("python:3.12.16-slim@", "codeberg.org/forgejo/forgejo:", "docker:29.10.1-dind@")
WORKSHOP6 = REPO / "workshops" / "070-agent-evals-vally"
STARTER = STUDIO / "starters" / "review-panel"
MIN_HOST_FREE = 2 * 1024**3
MIN_ENGINE_FREE = 4 * 1024**3
PROJECT = "aetherworks-studio"

results: list[tuple[bool, str, str]] = []


def check(ok: bool, what: str, repair: str = "") -> bool:
    results.append((ok, what, repair))
    print(f"{'ok  ' if ok else 'FAIL'}  {what}")
    if not ok and repair:
        print(f"      repair: {repair}")
    return ok


def docker(*args: str, timeout: float = 60) -> subprocess.CompletedProcess:
    return subprocess.run(["docker", *args], capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=timeout, check=False)


def version_tuple(text: str) -> tuple[int, ...]:
    out = []
    for part in text.split(".")[:3]:
        digits = "".join(c for c in part if c.isdigit())
        out.append(int(digits) if digits else 0)
    return tuple(out)


def gib(n: float) -> str:
    return f"{n / 1024**3:.1f} GiB"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def check_docker() -> bool:
    if not check(bool(shutil.which("docker")), "docker CLI on PATH",
                 "Install Docker Desktop (Windows) or Docker Engine (Linux)."):
        return False
    proc = docker("version", "--format", "{{json .}}", timeout=30)
    if not check(proc.returncode == 0, "Docker engine reachable",
                 "Start Docker Desktop (or the docker service) and retry."):
        return False
    info = json.loads(proc.stdout)
    server = info.get("Server") or {}
    check(server.get("Os") == "linux", f"Linux containers (engine OS: {server.get('Os')})",
          "Docker Desktop: right-click the tray icon -> 'Switch to Linux containers'.")
    ver = server.get("Version", "0")
    check(version_tuple(ver) >= MIN_ENGINE, f"Docker engine {ver} (need >= "
          f"{'.'.join(map(str, MIN_ENGINE))})", "Update Docker Desktop / Docker Engine.")
    comp = subprocess.run(["docker", "compose", "version", "--short"], capture_output=True,
                          text=True, check=False)
    cver = comp.stdout.strip()
    check(comp.returncode == 0 and version_tuple(cver) >= MIN_COMPOSE,
          f"Docker Compose {cver or 'missing'} (need >= {'.'.join(map(str, MIN_COMPOSE))})",
          "Install the Docker Compose v2 plugin (bundled with Docker Desktop).")
    return True


def check_disk(inventory: dict | None) -> None:
    free = shutil.disk_usage(REPO).free
    check(free >= MIN_HOST_FREE, f"free disk on the repository drive: {gib(free)} "
          f"(need >= {gib(MIN_HOST_FREE)})", "Free space on the drive that holds the checkout.")
    image = (inventory or {}).get("images", {}).get("runner", {}).get("tag")
    if not image or docker("image", "inspect", image).returncode != 0:
        check(False, "free disk inside Docker (not measured: runner image missing)",
              f"Run {PREPARE} while online.")
        return
    proc = docker("run", "--rm", "--pull", "never", "--network", "none", "--entrypoint",
                  "python", image, "-I", "-c",
                  "import shutil;print(shutil.disk_usage('/').free)", timeout=120)
    try:
        engine_free = int(proc.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        check(False, "free disk inside Docker (probe failed)", proc.stderr.strip()[-200:])
        return
    check(engine_free >= MIN_ENGINE_FREE, f"free disk inside Docker: {gib(engine_free)} "
          f"(need >= {gib(MIN_ENGINE_FREE)})",
          "Docker Desktop: Settings -> Resources -> increase the disk limit, or "
          "`docker system prune` unused images.")


def studio_ports() -> str:
    proc = docker("ps", "--filter", f"label=com.docker.compose.project={PROJECT}",
                  "--filter", "label=com.docker.compose.service=ingress", "--format", "{{.Ports}}")
    return proc.stdout


def check_ports() -> None:
    held = None
    for port in PORTS:
        with socket.socket() as sock:
            sock.settimeout(1)
            busy = sock.connect_ex(("127.0.0.1", port)) == 0
        if busy:
            held = studio_ports() if held is None else held
            if f"127.0.0.1:{port}->" in held:
                check(True, f"port 127.0.0.1:{port} is held by this Studio's ingress "
                      "(stack already up)")
                continue
        check(not busy, f"port 127.0.0.1:{port} free",
              f"Stop the process listening on {port} (Windows: `Get-NetTCPConnection "
              f"-LocalPort {port}`; Linux: `ss -ltnp 'sport = :{port}'`), then retry.")


def load_inventory() -> dict | None:
    if not INVENTORY.is_file():
        check(False, "release inventory present (ux-workspace/studio/.state/release/inventory.json)",
              f"Run {PREPARE} while online.")
        return None
    try:
        data = json.loads(INVENTORY.read_text(encoding="utf-8"))
        ok = data.get("schema") == 1 and bool(data.get("release_id")) and all(
            str(e.get("starter_revision", "")).startswith("sha256:")
            for e in data.get("exercises", {}).values()) and bool(data.get("exercises"))
    except (ValueError, AttributeError):
        ok, data = False, None
    check(ok, f"release inventory valid ({(data or {}).get('release_id', 'unreadable')})",
          f"Re-run {PREPARE}.")
    return data if ok else None


def check_images(inventory: dict | None) -> None:
    if not inventory:
        return
    for img in inventory.get("images", {}).values():
        proc = docker("image", "inspect", "--format", "{{.Id}}", img["tag"])
        present = proc.returncode == 0
        same = present and proc.stdout.strip() == img["id"]
        what = f"image {img['tag']}" + ("" if present else " present")
        if present and not same:
            check(False, f"{what} matches the inventory id",
                  f"The local image was rebuilt or replaced; re-run {PREPARE}.")
        else:
            check(present, f"{what} ({img['id'][7:19]})" if present else what,
                  f"Run {PREPARE} while online (images are never pulled or built at start).")
    for ref, base in inventory.get("base_images", {}).items():
        proc = docker("image", "inspect", "--format", "{{.Id}}", ref)
        present = proc.returncode == 0
        same = present and proc.stdout.strip() == base["id"]
        name = ref.split("@")[0]
        if not ref.startswith(RUNTIME_BASES):
            print(f"info  base image {name} is build-only "
                  f"({'present' if present else 'not present'}; not needed to start)")
            continue
        needed = " (linux-engine profile)" if name.startswith("docker:") else ""
        check(same, f"base image {name}{needed} present with the recorded digest",
              f"Run {PREPARE} while online." if not present else
              f"{ref} differs from the image recorded at preparation; re-run {PREPARE} "
              "while online so the inventory matches the images on this host.")


def check_wheelhouse(inventory: dict | None) -> None:
    if not inventory:
        return
    for group, wheels in inventory.get("wheels", {}).items():
        missing, changed = [], []
        for w in wheels:
            path = WHEELS / group / w["file"]
            if not path.is_file():
                missing.append(w["file"])
            elif sha256_file(path) != w["sha256"]:
                changed.append(w["file"])
        check(bool(wheels) and not missing and not changed,
              f"wheelhouse {group}: {len(wheels)} wheels"
              + (f", missing {missing[:3]}" if missing else "")
              + (f", hash mismatch {changed[:3]}" if changed else ""),
              f"Run {PREPARE} while online.")
    assets = inventory.get("npm_assets", [])
    bad = []
    for asset in assets:
        path = STATE / "vendor" / "npm" / f"{asset['name']}-{asset['version']}.tgz"
        digest = ("sha512-" + base64.b64encode(hashlib.sha512(path.read_bytes()).digest()).decode()
                  if path.is_file() else None)
        if digest != asset["integrity"]:
            bad.append(f"{asset['name']}@{asset['version']}")
    check(bool(assets) and not bad, f"vendored WebUI browser assets: {len(assets)} npm tarballs"
          + (f", missing or changed {bad}" if bad else ""), f"Run {PREPARE} while online.")


def _w6_locked() -> dict:
    out = {}
    path = WORKSHOP6 / "evals" / "30-stored-run" / "HASHES"
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            parts = line.split("  ", 1)
            if len(parts) == 2 and len(parts[0]) == 64 and not line.startswith("#"):
                out[parts[1].strip()] = parts[0]
    return out


def _starter_tree() -> str | None:
    meta_path = STARTER / "starter.json"
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        files = {name: (STARTER / name).read_bytes().replace(b"\r\n", b"\n")
                 for name in meta["files"]}
    except (OSError, ValueError, KeyError, TypeError):
        return None
    tree = "\n".join(f"{hashlib.sha256(b).hexdigest()}  {n}" for n, b in sorted(files.items()))
    return hashlib.sha256((tree + "\n").encode()).hexdigest()


def check_slice_b(inventory: dict | None) -> None:
    if not inventory:
        return
    if inventory.get("slice") != "b":
        check(False, "release inventory prepared for slice B",
              "Run python ux-workspace/studio/scripts/prepare.py --slice b while online.")
        return
    lock = WORKSHOP6 / "package-lock.json"
    want = inventory.get("locks", {}).get("workshop6_package_lock")
    check(lock.is_file() and sha256_file(lock) == want,
          "Workshop 7 package-lock.json unchanged since the evaluator image was built",
          f"Re-run {PREPARE} while online (npm deps are installed from the lockfile at prepare).")
    ev = inventory.get("evaluator") or {}
    check(bool(ev.get("hash_locked")) and _w6_locked() == ev.get("hash_locked")
          and not ev.get("hash_mismatch"),
          f"evaluator image holds the hash-locked Workshop 7 files "
          f"({len(ev.get('hash_locked') or {})} files, Vally {ev.get('vally', '?')})",
          f"evals/30-stored-run/HASHES changed since prepare: re-run {PREPARE} "
          "(never edit HASHES to make a check pass).")
    st = (inventory.get("starters") or {}).get("review-panel") or {}
    check(bool(st.get("starter_commit")) and st.get("tree_sha256") == _starter_tree(),
          f"starter review-panel commit {str(st.get('starter_commit', 'missing'))[:12]} "
          "matches the source tree", f"Re-run {PREPARE} (starter files changed).")


def main() -> int:
    print("AetherWorks Studio preflight (offline; never pulls or builds)")
    docker_ok = check_docker()
    inventory = load_inventory()
    check_ports()
    if docker_ok:
        check_disk(inventory)
        check_images(inventory)
    check_wheelhouse(inventory)
    check_slice_b(inventory)
    failed = [r for r in results if not r[0]]
    print(f"\n{len(results) - len(failed)}/{len(results)} checks passed.")
    if failed:
        print("Not ready. Fix the FAIL lines above (repairs listed), then run preflight again.")
        return 1
    print("Ready: docker compose -f ux-workspace/studio/compose.yaml up -d --pull never --no-build")
    return 0


if __name__ == "__main__":
    sys.exit(main())
