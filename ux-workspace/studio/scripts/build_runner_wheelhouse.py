"""Build the offline wheelhouse for the Python 3.14 live runner image (slice C, T-C12, R20).

Run from the repository root (needs Docker with the Linux engine and network access; this is a
prepare-time step, never a learner step)::

    python ux-workspace/studio/scripts/build_runner_wheelhouse.py [--out DIR]

Default output: ``ux-workspace/studio/.state/wheelhouse/runner-py314`` (git-ignored). It holds:

``hermes-requirements.txt``
    ``uv export --frozen --no-dev --no-emit-project`` of ``external/hermes-agent/uv.lock`` (core
    dependencies only, no extras), hashes kept; downloaded and installed with ``--no-deps``
    because it is uv's complete locked closure, including uv's dependency overrides that pip's
    resolver would reject. Requirements that name a URL or VCS source
    (``name @ git+https://…``) cannot be installed offline with ``--require-hashes`` and are
    skipped; each one is listed in ``wheelhouse.json`` with its marker (R20: "optional extras
    that need git+/URL sources skipped").
``build-requirements.txt``
    The build backend for the two local packages, hash-pinned: ``setuptools`` at the version
    Hermes's ``pyproject.toml`` pins (it also satisfies Workshop 4's ``setuptools>=77``) and
    ``wheel``. Hermes refuses wheel builds outside Nix, so the image installs it editable from
    its source (``build_editable``), with no build isolation and no index.
``*.whl``
    Every wheel, downloaded by ``pip download --only-binary=:all: --require-hashes`` inside the
    pinned ``python:3.14.10-slim`` image so the markers resolve for Linux / CPython 3.14.
``wheelhouse.json``
    Provenance: base image, Hermes submodule commit and dirty flag, requirement digests, wheel
    file names with sha256, skipped requirements, and the check that Workshop 4's runtime
    dependencies (``requests``, ``ruamel.yaml``) are satisfied by Hermes's pins, so Workshop 4
    installs with ``--no-deps`` on top of the same environment.

Nothing here reads a secret or writes outside ``--out``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

STUDIO = Path(__file__).resolve().parents[1]
REPO = STUDIO.parents[1]
HERMES = REPO / "external" / "hermes-agent"
WORKSHOP2 = REPO / "workshops" / "040-personal-agent-multilora"
DEFAULT_OUT = STUDIO / ".state" / "wheelhouse" / "runner-py314"
PY314_BASE = ("python:3.14.10-slim"
              "@sha256:f57c4c23b985d95deea5bc5249e2f9c8a512b4cc9d5d3fd31900cbd2f5f0a604")
WHEEL_PIN = "wheel==0.45.1"
WHEEL_RE = re.compile(r"^(?P<name>[A-Za-z0-9_.]+)-(?P<version>[^-]+)-.+\.whl$")
SPEC_RE = re.compile(r"(==|>=|<=|!=|~=|>|<)\s*([0-9][0-9A-Za-z.]*)")


def log(msg: str) -> None:
    print(f"build-runner-wheelhouse: {msg}", flush=True)


def run(argv: list[str], *, cwd: Path = REPO, capture: bool = False) -> str:
    done = subprocess.run(argv, cwd=cwd, check=True, text=True, encoding="utf-8",
                          stdout=subprocess.PIPE if capture else None)
    return done.stdout or ""


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def split_blocks(export: str) -> tuple[list[str], list[dict[str, str]]]:
    """Keep hash-pinned index requirements; return (kept blocks, skipped URL/VCS entries)."""
    blocks: list[list[str]] = []
    for line in export.splitlines():
        if not line.strip() or line.lstrip().startswith("#") and not line.startswith(" "):
            continue
        if line[0].isspace() and blocks:
            blocks[-1].append(line)
        elif not line[0].isspace():
            blocks.append([line])
    kept, skipped = [], []
    for block in blocks:
        head = block[0]
        if " @ " in head.split(";", 1)[0]:
            name, _, rest = head.partition(" @ ")
            marker = rest.split(";", 1)[1].strip() if ";" in rest else ""
            skipped.append({"name": name.strip(), "marker": marker})
            continue
        kept.append("\n".join(block))
    return kept, skipped


def pip_download(out: Path, req: Path, extra: list[str]) -> None:
    argv = ["docker", "run", "--rm", "--pull", "never",
            "-v", f"{out.resolve()}:/out", "-v", f"{req.parent.resolve()}:/req:ro",
            PY314_BASE, "python", "-m", "pip", "download", "--disable-pip-version-check",
            "--no-cache-dir", "--only-binary=:all:", "-d", "/out", "-r", f"/req/{req.name}",
            *extra]
    run(argv)


def version_tuple(value: str) -> tuple[int, ...]:
    return tuple(int(p) for p in re.findall(r"\d+", value)[:4])


def satisfies(version: str, spec: str) -> bool:
    have = version_tuple(version)
    for op, want_raw in SPEC_RE.findall(spec):
        want = version_tuple(want_raw)
        ok = {"==": have == want, ">=": have >= want, "<=": have <= want, ">": have > want,
              "<": have < want, "!=": have != want,
              "~=": have >= want and have[:len(want) - 1] == want[:len(want) - 1]}[op]
        if not ok:
            return False
    return True


def check_workshop2(wheels: dict[str, str]) -> list[dict[str, object]]:
    """Workshop 4's runtime dependencies must be met by the downloaded Hermes pins."""
    deps = tomllib.loads((WORKSHOP2 / "pyproject.toml").read_text("utf-8"))["project"][
        "dependencies"]
    results = []
    for dep in deps:
        m = re.match(r"^\s*([A-Za-z0-9_.-]+)\s*(.*)$", dep)
        assert m, dep
        name, spec = norm(m.group(1)), m.group(2)
        have = wheels.get(name)
        results.append({"requirement": dep, "wheel_version": have,
                        "satisfied": bool(have) and satisfies(have, spec)})
    return results


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = ap.parse_args(argv)
    out: Path = args.out
    out.mkdir(parents=True, exist_ok=True)
    for old in out.glob("*.whl"):
        old.unlink()

    log("exporting external/hermes-agent/uv.lock (core dependencies, hashes kept)")
    export = run(["uv", "export", "--frozen", "--offline", "--no-dev", "--no-emit-project",
                  "--no-header", "--format", "requirements.txt"], cwd=HERMES, capture=True)
    kept, skipped = split_blocks(export)
    req = out / "hermes-requirements.txt"
    req.write_text("\n".join(kept) + "\n", encoding="utf-8", newline="\n")
    for item in skipped:
        log(f"skipped URL/VCS requirement {item['name']} ({item['marker'] or 'no marker'})")
    log(f"downloading {len(kept)} Hermes requirements for Linux / CPython 3.14")
    # --no-deps: the export is uv's complete locked closure, including uv.lock's
    # override-dependencies (e.g. pillow over browser-harness's exact pin), which pip's resolver
    # would reject as a conflict. The image installs it the same way.
    pip_download(out, req, ["--require-hashes", "--no-deps"])

    build_pins = tomllib.loads((HERMES / "pyproject.toml").read_text("utf-8"))[
        "build-system"]["requires"]
    setuptools_pin = next(p for p in build_pins if norm(p.split("=")[0]) == "setuptools")
    tools = out / ".build-tools"
    shutil.rmtree(tools, ignore_errors=True)
    tools.mkdir()
    (tools / "build-tools.in").write_text(f"{setuptools_pin}\n{WHEEL_PIN}\n", encoding="utf-8",
                                          newline="\n")
    log(f"downloading build tools ({setuptools_pin}, {WHEEL_PIN})")
    pip_download(tools, tools / "build-tools.in", ["--no-deps"])
    lines = []
    for whl in sorted(tools.glob("*.whl")):
        m = WHEEL_RE.match(whl.name)
        assert m, whl.name
        shutil.copy2(whl, out / whl.name)
        lines.append(f"{norm(m.group('name'))}=={m.group('version')} "
                     f"--hash=sha256:{sha256_file(whl)}")
    shutil.rmtree(tools)
    (out / "build-requirements.txt").write_text("\n".join(lines) + "\n", encoding="utf-8",
                                                newline="\n")

    wheels = {}
    listing = []
    for whl in sorted(out.glob("*.whl")):
        m = WHEEL_RE.match(whl.name)
        if not m:
            raise SystemExit(f"unexpected wheel name {whl.name}")
        wheels[norm(m.group("name"))] = m.group("version")
        listing.append({"file": whl.name, "sha256": sha256_file(whl),
                        "bytes": whl.stat().st_size})
    w2 = check_workshop2(wheels)
    dirty = bool(run(["git", "status", "--porcelain"], cwd=HERMES, capture=True).strip())
    manifest = {
        "schema": 1,
        "base_image": PY314_BASE,
        "hermes_agent": {"commit": run(["git", "rev-parse", "HEAD"], cwd=HERMES,
                                       capture=True).strip(), "dirty": dirty},
        "hermes_requirements_sha256": sha256_file(req),
        "build_requirements_sha256": sha256_file(out / "build-requirements.txt"),
        "skipped_requirements": skipped,
        "workshop2_dependencies": w2,
        "wheels": listing,
    }
    (out / "wheelhouse.json").write_text(json.dumps(manifest, indent=2) + "\n",
                                         encoding="utf-8", newline="\n")
    log(f"{len(listing)} wheels in {out}")
    if not all(d["satisfied"] for d in w2):
        log("Workshop 4 runtime dependencies are NOT satisfied by the Hermes pins: "
            + json.dumps(w2))
        return 1
    if dirty:
        log("warning: external/hermes-agent has local changes; the image records dirty=true")
    return 0


if __name__ == "__main__":
    sys.exit(main())
