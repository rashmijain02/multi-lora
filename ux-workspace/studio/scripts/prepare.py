"""Online preparation for AetherWorks Studio slices A and B (T-A38, T-B33). Stdlib only;
owner-approved run.

Run from the repository root while online, once per release:

    python ux-workspace/studio/scripts/prepare.py --slice b

``--slice b`` (the default and the only accepted value: compose.yaml now holds the slice-B
stack, which includes everything slice A needs) prepares every image the stack uses.

Steps (the only steps that need the network are 1, 2, 2b and the image builds in 4; everything
is local afterwards and the stack runs offline):
  1. Verify and pull the pinned upstream images. Every reference is ``<tag>@sha256:<digest>``
     (``BASE_IMAGES``): the tag is pulled if missing (``--refresh-bases`` pulls again) and must
     still resolve to the pinned digest, otherwise prepare stops ("tag moved"). Slice B adds
     Forgejo 15.0.12 rootless, code-server 4.146.0 and Node 22 (evaluator runtime + npm).
  2. Fill the wheelhouse ``ux-workspace/studio/.state/wheelhouse`` (git-ignored) by running
     ``pip download`` inside the pinned Python base image, so markers resolve for Linux:
       runner/      wheels of ``uv export --frozen`` of Workshop 4's ``uv.lock`` (hashes kept)
                    + a pinned setuptools for the local package build
       webui/       hermes-webui ``requirements.txt`` resolved once into a hash lock
                    (``requirements.lock.txt``; reused on later runs unless ``--relock-webui``)
       acceptance/  ``acceptance/requirements.txt`` (playwright 1.57.0 + pytest)
  3. Stage the review, runner and evaluator build contexts under ``.state/build`` from an
     explicit allowlist (no ``.env*``, ``.venv``, ``artifacts``, notebooks, ``node_modules``,
     real mail or personal configuration; the runner gets the fixed ``images/operators.json``;
     the evaluator gets only the Workshop 7 files its checks use, see ``W6_FILES``).
  4. ``docker compose build`` runner, review, ingress, acceptance (no package index: every
     Python install is ``--no-index`` from the wheelhouse) and the slice-B images projects
     (git from the base distribution), ide, preview and evaluator (Workshop 7 ``npm ci`` from
     its lockfile, no install scripts).
  5. Inside the built images: compute ``starter_revision`` with
     ``registry.compute_starter_revision`` over the packaged Workshop 4 copy (bytes as shipped),
     and run the Hub ``--check``.
  2b. Fetch the browser assets WebUI core would load from cdn.jsdelivr.net (xterm, addons,
     prismjs, pdfjs-dist, mermaid) from the npm registry into ``.state/vendor/npm`` and verify
     each tarball against the registry's ``dist.integrity``; the review build extracts them
     (images/vendor_webui_assets.py) so the offline stack never needs a CDN.
  5b. Slice B, inside the built images: the deterministic ``review-panel`` starter commit and
     tree hash (projects image), the git version (projects), node/npm/Vally versions and the
     hash-locked Workshop 7 files (evaluator).
  6. Write the release inventory ``ux-workspace/studio/.state/release/inventory.json``:
     release id, starter revisions, image ids/sizes, base-image digests, source revisions
     (repository HEAD, submodule SHAs, dirty flags), lock and wheel hashes, staged-context
     digests and the packaged extension ids. Compose mounts it read-only into review/runner.

Use ``--reuse-wheelhouse`` to skip step 2 when the wheelhouse is already complete.
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import fnmatch
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path

STUDIO = Path(__file__).resolve().parents[1]
REPO = STUDIO.parents[1]
STATE = STUDIO / ".state"
BUILD = STATE / "build"
WHEELS = STATE / "wheelhouse"
RELEASE = STATE / "release"
INVENTORY = RELEASE / "inventory.json"
COMPOSE = STUDIO / "compose.yaml"
PROJECT = "aetherworks-studio"

# Upstream images: tag + digest. prepare verifies the tag still resolves to the digest; Compose
# and the Dockerfiles reference exactly these strings (tests/test_packaging.py).
PY_BASE = ("python:3.12.16-slim"
           "@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016")
PLAYWRIGHT_BASE = ("mcr.microsoft.com/playwright/python:v1.57.0-noble"
                   "@sha256:3de745b23fc4b33fccbcb3f592ee52dd5c80ce79f19f839c825ce23364e403c1")
DIND = ("docker:29.10.1-dind"
        "@sha256:788c403e819858c41171119a6fa32ac79431d3ea5b50596a9712a5a7db5a1679")
FORGEJO = ("codeberg.org/forgejo/forgejo:15.0.12-rootless"
           "@sha256:b670d7724274e1d5c7801b76017b7267e6e5432aa4fe8bed49f781d09476b9dd")
CODE_SERVER = ("codercom/code-server:4.146.0"
               "@sha256:fc708b18f6c613b5a9d00f1d1801e58376d3df9c5b5de77f5c02d67b711f99c9")
NODE_BASE = ("node:22.23.5-trixie-slim"
             "@sha256:f0960f8dc047f358e3fb428f36ccba21732194fa5f0cac849f401e63e62fb9e6")
HELPER = "python:3.12-slim"          # run_acceptance.py helper container (same digest as PY_BASE)
BASE_IMAGES = (PY_BASE, PLAYWRIGHT_BASE, DIND, FORGEJO, CODE_SERVER, NODE_BASE)
IMAGES = {
    "runner": "aetherworks-studio/runner:slice-a",
    "review": "aetherworks-studio/review:slice-a",
    "ingress": "aetherworks-studio/ingress:slice-a",
    "acceptance": "aetherworks-studio/acceptance:slice-a",
    "projects": "aetherworks-studio/projects:slice-b",
    "ide": "aetherworks-studio/ide:slice-b",
    "preview": "aetherworks-studio/preview:slice-b",
    "evaluator": "aetherworks-studio/evaluator:slice-b",
}
SLICES = ("b",)
SETUPTOOLS = "setuptools==80.9.0"  # build backend for the local Workshop 4 package only

VENDOR = STATE / "vendor" / "npm"
# Browser assets Hermes WebUI core loads from cdn.jsdelivr.net (static/index.html, boot.js, ui.js).
# Fetched from the npm registry, verified against dist.integrity, served by the review image.
NPM_ASSETS = (  # (package, version, subpaths extracted to static/vendor/npm/<pkg>@<version>/)
    ("xterm", "5.3.0", ["css/", "lib/"]),
    ("xterm-addon-fit", "0.8.0", ["lib/"]),
    ("xterm-addon-web-links", "0.9.0", ["lib/"]),
    ("prismjs", "1.29.0", ["components/", "plugins/", "themes/"]),
    ("pdfjs-dist", "4.9.155", ["build/", "cmaps/", "standard_fonts/"]),
    ("mermaid", "10.9.3", ["dist/mermaid.min.js"]),
)
NPM_REGISTRY = "https://registry.npmjs.org/"

WORKSHOP2 = REPO / "workshops" / "040-personal-agent-multilora"
WORKSHOP6 = REPO / "workshops" / "070-agent-evals-vally"
# Workshop 7 files the evaluator image needs (contracts §12): npm manifest + lockfile, the Vally
# wrapper, eval specs (incl. the hash-locked 30-stored-run), the grader, the hidden key used by
# the stored-run and negative-control checks, and the executor package.
W6_FILES = ("package.json", "package-lock.json", "scripts/vally.mjs", "graders/check-draft.mjs",
            "hidden/priya.expected.json", "vally-hermes-executor/package.json")
W6_TREES = ("evals", "vally-hermes-executor/src")
STARTER_DIR = STUDIO / "starters" / "review-panel"
WEBUI = REPO / "external" / "hermes-webui"
ACCEPTANCE_REQ = STUDIO / "acceptance" / "requirements.txt"

# Never packaged, at any depth.
EXCLUDED_DIRS = {".git", ".github", ".venv", "venv", "node_modules", "__pycache__",
                 ".pytest_cache", ".ruff_cache", ".mypy_cache", "artifacts", ".state", "runs",
                 "upstream"}
EXCLUDED_FILES = (".env*", "*.pyc", "*.pyo", "*.ipynb", ".git", "*.egg-info", ".DS_Store")
WEBUI_TOP_EXCLUDES = {"tests", "docs", "nix"}

PERSONAL_FILES = ("config/operators.json",)  # Workshop 4 personal config, replaced by a fixed file


def log(msg: str) -> None:
    print(f"prepare: {msg}", flush=True)


def run(argv: list[str], *, cwd: Path = REPO, capture: bool = False, check: bool = True,
        timeout: float | None = None) -> subprocess.CompletedProcess:
    proc = subprocess.run(argv, cwd=cwd, capture_output=capture, text=capture, timeout=timeout,
                          check=False, encoding="utf-8" if capture else None,
                          errors="replace" if capture else None)
    if check and proc.returncode != 0:
        detail = (proc.stderr or "")[-800:] if capture else ""
        raise SystemExit(f"prepare: command failed ({proc.returncode}): "
                         f"{' '.join(argv[:6])} ...\n{detail}")
    return proc


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def rel(path: Path) -> str:
    return path.resolve().relative_to(REPO).as_posix()


# ---------------------------------------------------------------------------------- docker

def docker_ok() -> dict:
    proc = run(["docker", "version", "--format", "{{json .}}"], capture=True, check=False)
    if proc.returncode != 0:
        raise SystemExit("prepare: Docker is not reachable. Start Docker Desktop and retry.")
    info = json.loads(proc.stdout)
    server = info.get("Server") or {}
    if server.get("Os") != "linux":
        raise SystemExit("prepare: Docker must run Linux containers (Docker Desktop: "
                         "'Switch to Linux containers').")
    compose = run(["docker", "compose", "version", "--short"], capture=True).stdout.strip()
    return {"server": server.get("Version"), "os": server.get("Os"),
            "arch": server.get("Arch"), "client": (info.get("Client") or {}).get("Version"),
            "compose": compose}


def image_inspect(ref: str) -> dict | None:
    proc = run(["docker", "image", "inspect", ref], capture=True, check=False)
    if proc.returncode != 0:
        return None
    return json.loads(proc.stdout)[0]


def split_pin(ref: str) -> tuple[str, str, str]:
    """``name:tag@sha256:x`` -> (``name:tag``, ``name``, ``sha256:x``)."""
    tagged, _, digest = ref.partition("@")
    name = tagged.rsplit(":", 1)[0] if ":" in tagged.rsplit("/", 1)[-1] else tagged
    if not digest.startswith("sha256:") or len(digest) != 71:
        raise ValueError(f"{ref} is not pinned by digest")
    return tagged, name, digest


def digest_matches(ref: str, repo_digests: list[str]) -> bool:
    _tagged, name, digest = split_pin(ref)
    short = name.removeprefix("docker.io/").removeprefix("library/")
    return any(d.split("@", 1)[1] == digest and d.split("@", 1)[0].removeprefix(
        "docker.io/").removeprefix("library/") == short for d in repo_digests if "@" in d)


def pull_bases(refresh: bool) -> dict:
    """Pull each pinned tag if needed and verify the tag resolves to the pinned digest."""
    out = {}
    for ref in BASE_IMAGES:
        tagged, _name, digest = split_pin(ref)
        if refresh or image_inspect(tagged) is None:
            log(f"pulling {tagged}")
            run(["docker", "pull", "--quiet", tagged])
        info = image_inspect(tagged)
        if info is None:
            raise SystemExit(f"prepare: base image {tagged} is still missing after pull")
        digests = info.get("RepoDigests") or []
        if not digest_matches(ref, digests):
            raise SystemExit(f"prepare: {tagged} does not resolve to the pinned {digest} "
                             f"(found {digests}); the tag moved. Stop and report; update the pin "
                             "only after review.")
        if image_inspect(ref) is None:
            raise SystemExit(f"prepare: {ref} is not addressable locally")
        out[ref] = {"tag": tagged, "digest": digest, "id": info["Id"],
                    "repo_digests": digests, "size": info.get("Size"),
                    "created": info.get("Created")}
        log(f"verified {tagged} = {digest[:19]}")
    if image_inspect(HELPER) is None:  # acceptance helper; same image as PY_BASE
        run(["docker", "tag", PY_BASE, HELPER])
    return out


# ------------------------------------------------------------------------------- wheelhouse

def pip_download(out_dir: Path, req_file: Path, extra: list[str]) -> None:
    """``pip download`` inside the pinned Linux Python image (markers resolve for Linux)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    argv = ["docker", "run", "--rm", "--pull", "never",
            "-v", f"{out_dir.resolve()}:/out", "-v", f"{req_file.parent.resolve()}:/req:ro",
            PY_BASE, "python", "-m", "pip", "download", "--disable-pip-version-check",
            "--no-cache-dir", "--only-binary=:all:", "-d", "/out",
            "-r", f"/req/{req_file.name}", *extra]
    run(argv)


WHEEL_RE = re.compile(r"^(?P<name>[A-Za-z0-9_.]+)-(?P<version>[^-]+)-.+\.whl$")


def wheel_list(directory: Path) -> list[dict]:
    return [{"file": p.name, "sha256": sha256_file(p), "bytes": p.stat().st_size}
            for p in sorted(directory.glob("*.whl"))]


def lock_from_wheels(directory: Path) -> str:
    lines = ["# Generated by ux-workspace/studio/scripts/prepare.py from the resolved wheels.",
             "# Installed with pip --no-index --require-hashes in images/review.Dockerfile."]
    for whl in sorted(directory.glob("*.whl")):
        m = WHEEL_RE.match(whl.name)
        if not m:
            raise SystemExit(f"prepare: unexpected wheel name {whl.name}")
        name = re.sub(r"[-_.]+", "-", m.group("name")).lower()
        lines.append(f"{name}=={m.group('version')} --hash=sha256:{sha256_file(whl)}")
    return "\n".join(lines) + "\n"


def clean_wheels(directory: Path) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    for whl in directory.glob("*.whl"):
        whl.unlink()


def fill_wheelhouse(relock_webui: bool) -> None:
    # runner: Workshop 4 runtime dependencies exactly as locked in uv.lock (hashes included).
    runner = WHEELS / "runner"
    clean_wheels(runner)
    export = run(["uv", "export", "--frozen", "--offline", "--no-dev", "--no-emit-project",
                  "--no-header", "--format", "requirements.txt"], cwd=WORKSHOP2,
                 capture=True).stdout
    (runner / "requirements.txt").write_text(export, encoding="utf-8", newline="\n")
    log("downloading Workshop 4 wheels (uv.lock export, --require-hashes)")
    pip_download(runner, runner / "requirements.txt", ["--require-hashes"])
    tools = WHEELS / ".build-tools"
    clean_wheels(tools)
    (tools / "build-tools.in").write_text(SETUPTOOLS + "\n", encoding="utf-8", newline="\n")
    pip_download(tools, tools / "build-tools.in", ["--no-deps"])
    (wheel,) = list(tools.glob("setuptools-*.whl"))
    shutil.copy2(wheel, runner / wheel.name)
    (runner / "build-requirements.txt").write_text(
        f"{SETUPTOOLS} --hash=sha256:{sha256_file(wheel)}\n", encoding="utf-8", newline="\n")
    shutil.rmtree(tools)

    # webui: resolve requirements.txt once into a hash lock; later runs install from the lock.
    webui = WHEELS / "webui"
    lock = webui / "requirements.lock.txt"
    clean_wheels(webui)
    if relock_webui or not lock.is_file():
        log("resolving hermes-webui requirements.txt into a hash lock")
        shutil.copy2(WEBUI / "requirements.txt", webui / "requirements.in.txt")
        pip_download(webui, webui / "requirements.in.txt", [])
        lock.write_text(lock_from_wheels(webui), encoding="utf-8", newline="\n")
    else:
        log("downloading hermes-webui wheels from the existing hash lock")
        pip_download(webui, lock, ["--require-hashes"])

    # acceptance: playwright + pytest (pinned in acceptance/requirements.txt).
    acc = WHEELS / "acceptance"
    clean_wheels(acc)
    log("downloading acceptance wheels (playwright 1.57.0, pytest)")
    shutil.copy2(ACCEPTANCE_REQ, acc / "requirements.txt")
    pip_download(acc, acc / "requirements.txt", [])


def wheelhouse_complete() -> bool:
    return all(any((WHEELS / g).glob("*.whl")) for g in ("runner", "webui", "acceptance")) and \
        (WHEELS / "webui" / "requirements.lock.txt").is_file() and \
        (WHEELS / "runner" / "build-requirements.txt").is_file()


# ------------------------------------------------------------------------------ npm assets

def sri_sha512(path: Path) -> str:
    return "sha512-" + base64.b64encode(hashlib.sha512(path.read_bytes()).digest()).decode()


def fetch_npm_assets() -> list[dict]:
    """Download each pinned npm tarball once; verify it against the registry's dist.integrity.

    Later runs reuse a tarball whose sha512 still equals the integrity recorded in
    ``.state/vendor/npm/manifest.json`` and do not contact the registry.
    """
    VENDOR.mkdir(parents=True, exist_ok=True)
    manifest_path = VENDOR / "manifest.json"
    known = {}
    if manifest_path.is_file():
        known = {(p["name"], p["version"]): p for p in
                 json.loads(manifest_path.read_text(encoding="utf-8"))["packages"]}
    packages = []
    for name, version, include in NPM_ASSETS:
        file = f"{name}-{version}.tgz"
        path = VENDOR / file
        entry = known.get((name, version))
        if not (entry and path.is_file() and sri_sha512(path) == entry["integrity"]):
            meta_url = f"{NPM_REGISTRY}{name}/{version}"
            req = urllib.request.Request(meta_url, headers={"User-Agent": "studio-prepare",
                                                            "Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=60) as resp:
                dist = json.load(resp)["dist"]
            tarball, integrity = dist["tarball"], dist["integrity"]
            if not tarball.startswith(NPM_REGISTRY) or not integrity.startswith("sha512-"):
                raise SystemExit(f"prepare: unexpected npm dist for {name}@{version}")
            log(f"downloading {name}@{version} from the npm registry")
            req = urllib.request.Request(tarball, headers={"User-Agent": "studio-prepare"})
            with urllib.request.urlopen(req, timeout=300) as resp:
                path.write_bytes(resp.read())
            if sri_sha512(path) != integrity:
                path.unlink()
                raise SystemExit(f"prepare: {name}@{version} does not match dist.integrity")
            entry = {"integrity": integrity, "tarball": tarball}
        packages.append({"name": name, "version": version, "file": file,
                         "integrity": entry["integrity"], "tarball": entry["tarball"],
                         "include": include, "bytes": path.stat().st_size})
    manifest_path.write_text(json.dumps({"packages": packages}, indent=2) + "\n",
                             encoding="utf-8", newline="\n")
    for stale in set(VENDOR.glob("*.tgz")) - {VENDOR / p["file"] for p in packages}:
        stale.unlink()
    return packages


# --------------------------------------------------------------------------- staged contexts

def excluded(path: Path) -> bool:
    if path.is_dir():
        return path.name in EXCLUDED_DIRS or path.name.endswith(".egg-info")
    return any(fnmatch.fnmatch(path.name, pat) for pat in EXCLUDED_FILES)


def copy_file(src: Path, ctx: Path, relpath: str) -> None:
    if not src.is_file():
        raise SystemExit(f"prepare: required file missing: {rel(src)}")
    dst = ctx / relpath
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, dst)  # bytes as stored; nothing is normalized


def copy_tree(src: Path, ctx: Path, relpath: str, top_excludes: set[str] = frozenset()) -> None:
    if not src.is_dir():
        raise SystemExit(f"prepare: required folder missing: {rel(src)}")
    for path in sorted(src.rglob("*")):
        parts = path.relative_to(src).parts
        if parts[0] in top_excludes or any(excluded(src.joinpath(*parts[: i + 1]))
                                             for i in range(len(parts))):
            continue
        if path.is_file():
            copy_file(path, ctx, f"{relpath}/{'/'.join(parts)}")


def workshop_manifests() -> list[tuple[str, dict]]:
    out = []
    for manifest in sorted((REPO / "workshops").glob("*/workshop.json")):
        out.append((manifest.parent.name, json.loads(manifest.read_text(encoding="utf-8"))))
    return out


NOTICE = """AetherWorks Studio, slice A ({image} image)

Contents and licenses:
- Hermes WebUI fork (external/hermes-webui): MIT License, see
  external/hermes-webui/LICENSE in this image.{webui_note}
- multi-lora repository files (ux-workspace, workshops, docs): no license file exists in the
  repository at build time; included for local, offline learner use only.
- Python packages installed from the wheelhouse: each package's license is in its
  *.dist-info folder inside the image's virtual environment.
Built by ux-workspace/studio/scripts/prepare.py; see the release inventory for revisions.
"""


def stage_review() -> Path:
    ctx = BUILD / "review"
    copy_tree(WEBUI, ctx, "external/hermes-webui", WEBUI_TOP_EXCLUDES)
    copy_file(REPO / "ux-workspace" / "hub" / "hub_sidecar.py", ctx, "ux-workspace/hub/hub_sidecar.py")
    stage_control(ctx)
    for name in ("review_supervisor.py", "healthcheck.py", "vendor_webui_assets.py"):
        copy_file(STUDIO / "images" / name, ctx, f"ux-workspace/studio/images/{name}")
    for wid, data in workshop_manifests():
        copy_file(REPO / "workshops" / wid / "workshop.json", ctx, f"workshops/{wid}/workshop.json")
        for doc in data.get("docs", []):
            copy_file(REPO / "docs" / wid / doc["path"], ctx, f"docs/{wid}/{doc['path']}")
    portal = REPO / "workshops" / "080-persona-portal"
    copy_file(portal / "sidecar" / "personadesk_sidecar.py", ctx,
              "workshops/080-persona-portal/sidecar/personadesk_sidecar.py")
    copy_tree(portal / "ux", ctx, "workshops/080-persona-portal/ux")
    (ctx / "NOTICE.txt").write_text(NOTICE.format(image="review", webui_note=""),
                                    encoding="utf-8", newline="\n")
    return ctx


def stage_control(ctx: Path) -> None:
    control = STUDIO / "control"
    for path in sorted(control.glob("*.py")) + [control / "registry.json"]:
        copy_file(path, ctx, f"ux-workspace/studio/control/{path.name}")


def stage_evaluator() -> Path:
    ctx = BUILD / "evaluator"
    for name in sorted((STUDIO / "evaluator").glob("*.py")):
        copy_file(name, ctx, f"ux-workspace/studio/evaluator/{name.name}")
    for name in ("healthcheck.py", "sqlite_holder.py"):
        copy_file(STUDIO / "images" / name, ctx, f"ux-workspace/studio/images/{name}")
    base = "workshops/070-agent-evals-vally"
    for name in W6_FILES:
        copy_file(WORKSHOP6 / name, ctx, f"{base}/{name}")
    for tree in W6_TREES:
        copy_tree(WORKSHOP6 / tree, ctx, f"{base}/{tree}")
    (ctx / "NOTICE.txt").write_text(
        "AetherWorks Studio, slice B (evaluator image)\n\n"
        "- Workshop 7 (workshops/070-agent-evals-vally) eval specs, grader, hidden key and executor;\n"
        "  no license file exists in the repository; local, offline learner use only.\n"
        "- npm packages from workshops/070-agent-evals-vally/package-lock.json (Vally 0.20.0 and\n"
        "  dependencies): each package's license is in node_modules/<name>/ inside the image.\n"
        "- Node.js (node:22 official image): MIT, see /usr/local/lib/node_modules/npm and\n"
        "  https://nodejs.org/ (license text ships with npm).\n",
        encoding="utf-8", newline="\n")
    return ctx


def stage_runner() -> Path:
    ctx = BUILD / "runner"
    base = "workshops/040-personal-agent-multilora"
    for name in ("pyproject.toml", "uv.lock", "workshop.json", "config/persona_permissions.json",
                 "scripts/fake_hermes.py"):
        copy_file(WORKSHOP2 / name, ctx, f"{base}/{name}")
    for folder in ("hermes_plugin", "fixtures", "policies", "profiles"):
        copy_tree(WORKSHOP2 / folder, ctx, f"{base}/{folder}")
    copy_file(STUDIO / "images" / "operators.json", ctx, f"{base}/config/operators.json")
    stage_control(ctx)
    for name in ("runner_entrypoint.py", "healthcheck.py"):
        copy_file(STUDIO / "images" / name, ctx, f"ux-workspace/studio/images/{name}")
    (ctx / "NOTICE.txt").write_text(
        NOTICE.format(image="runner", webui_note=" (not included in this image)"),
        encoding="utf-8", newline="\n")
    return ctx


def context_digest(ctx: Path) -> dict:
    lines = [f"{sha256_file(p)}  {p.relative_to(ctx).as_posix()}"
             for p in sorted(ctx.rglob("*")) if p.is_file()]
    manifest = "\n".join(lines) + "\n"
    (BUILD / f"{ctx.name}.files.txt").write_text(manifest, encoding="utf-8", newline="\n")
    forbidden = [ln.split("  ", 1)[1] for ln in lines
                 if any(fnmatch.fnmatch(Path(ln.split('  ', 1)[1]).name, pat)
                        for pat in (".env*", "*.ipynb"))
                 or "/.venv/" in ln or "/artifacts/" in ln or "/node_modules/" in ln]
    if forbidden:
        raise SystemExit(f"prepare: staged context {ctx.name} contains excluded files: {forbidden[:5]}")
    return {"files": len(lines), "sha256": hashlib.sha256(manifest.encode()).hexdigest(),
            "file_list": rel(BUILD / f"{ctx.name}.files.txt")}


# -------------------------------------------------------------------------- build + checks

def compose(*args: str, capture: bool = False, check: bool = True) -> subprocess.CompletedProcess:
    return run(["docker", "compose", "-f", str(COMPOSE), "-p", PROJECT, *args],
               capture=capture, check=check)


STARTER_CODE = r"""
import json, sys
sys.path.insert(0, '/opt/studio/ux-workspace/studio/control')
from pathlib import Path
from registry import load_registry, compute_starter_revision, starter_manifest
root = Path('/opt/studio/workshops/040-personal-agent-multilora')
reg = load_registry(inventory_path=None)
out = {}
for ex in reg.exercises.values():
    manifest = starter_manifest(root, ex)
    out[ex.exercise_id] = {'starter_revision': compute_starter_revision(root, ex),
                           'starter_files': len(manifest.splitlines()),
                           'manifest_sha256': __import__('hashlib').sha256(manifest.encode()).hexdigest()}
print(json.dumps(out))
"""

EXT_CODE = r"""
import json
m = json.load(open('/opt/studio/external/hermes-webui/extensions/studio-manifest.json'))
print(json.dumps([{'id': e['id'], 'sidecar': (e.get('sidecar') or {}).get('origin')}
                  for e in m.get('extensions', [])]))
"""


STARTER_COMMIT_CODE = r"""
import hashlib, json, sys
sys.path[:0] = ['/opt/studio/ux-workspace/studio/projects', '/opt/studio/ux-workspace/studio/control']
from pathlib import Path
import projects as P
d = Path('/opt/studio/ux-workspace/studio/starters/review-panel')
spec = P.load_starter(d)
tree = '\n'.join(f'{hashlib.sha256(b).hexdigest()}  {n}' for n, b in sorted(spec.files.items()))
print(json.dumps({spec.starter_id: {
    'starter_commit': P.compute_starter_commit(d), 'title': spec.title,
    'heading_id': spec.heading_id, 'files': sorted(spec.files),
    'tree_sha256': hashlib.sha256((tree + '\n').encode()).hexdigest(),
    'git': open('/opt/git-version.txt').read().strip()}}))
"""

EVALUATOR_CODE = r"""
import json, subprocess, sys
sys.path.insert(0, '/opt/studio/ux-workspace/studio/evaluator')
from pathlib import Path
import stored_run as SR
w6 = Path('/opt/studio/workshops/070-agent-evals-vally')
def out(*argv):
    return subprocess.run(argv, capture_output=True, text=True, check=True, cwd=w6).stdout.strip()
locked = {}
for line in (w6 / SR.HASHES_REL).read_text(encoding='utf-8').splitlines():
    m = SR.HASHES_LINE.match(line)
    if m:
        locked[m.group(2)] = m.group(1)
cli = json.loads((w6 / 'node_modules/@microsoft/vally-cli/package.json').read_text())
lib = json.loads((w6 / 'node_modules/@microsoft/vally/package.json').read_text())
print(json.dumps({'node': out('node', '--version'), 'npm': out('npm', '--version'),
                  'vally_cli': cli['version'], 'vally': lib['version'],
                  'hash_locked': locked, 'hash_mismatch': SR.verify_locked_hashes(w6)}))
"""


def in_image(image: str, python: str, *args: str) -> str:
    proc = run(["docker", "run", "--rm", "--pull", "never", "--network", "none", "--user",
                "65534:65534", "--entrypoint", python, image, *args], capture=True)
    return proc.stdout.strip()


def git(*args: str, cwd: Path = REPO) -> str:
    return run(["git", *args], cwd=cwd, capture=True, check=False).stdout.strip()


def sources() -> dict:
    status = git("status", "--porcelain")
    subs = {}
    for line in git("submodule", "status").splitlines():
        m = re.match(r"^([ +\-U]?)([0-9a-f]{40}) (\S+)", line)
        if m:
            path = m.group(3)
            initialized = m.group(1) != "-"
            head = git("rev-parse", "HEAD", cwd=REPO / path) if initialized else None
            dirty = bool(git("status", "--porcelain", cwd=REPO / path)) if initialized else None
            subs[path] = {"recorded": m.group(2), "head": head, "dirty": dirty,
                          "initialized": initialized}
    return {"repo_head": git("rev-parse", "HEAD"), "repo_branch": git("branch", "--show-current"),
            "repo_dirty": bool(status), "repo_changed_paths": len(status.splitlines()),
            "submodules": subs}


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--slice", choices=SLICES, default="b",
                    help="stack to prepare (b: the full compose.yaml, slice A included)")
    ap.add_argument("--refresh-bases", action="store_true", help="pull base images again")
    ap.add_argument("--reuse-wheelhouse", action="store_true",
                    help="skip pip download when the wheelhouse is complete")
    ap.add_argument("--relock-webui", action="store_true",
                    help="re-resolve hermes-webui requirements.txt into a new hash lock")
    return ap.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if not shutil.which("docker"):
        raise SystemExit("prepare: docker not found on PATH")
    if not shutil.which("uv"):
        raise SystemExit("prepare: uv not found on PATH (needed to export Workshop 4's uv.lock)")

    host = docker_ok()
    log(f"Docker {host['server']} ({host['os']}/{host['arch']}), Compose {host['compose']}")
    bases = pull_bases(args.refresh_bases)

    if args.reuse_wheelhouse and wheelhouse_complete():
        log("reusing the existing wheelhouse")
    else:
        fill_wheelhouse(args.relock_webui)

    npm_assets = fetch_npm_assets()
    log(f"npm assets verified: {', '.join(p['name'] + '@' + p['version'] for p in npm_assets)}")

    if BUILD.exists():
        shutil.rmtree(BUILD)
    BUILD.mkdir(parents=True)
    contexts = {"review": context_digest(stage_review()), "runner": context_digest(stage_runner()),
                "evaluator": context_digest(stage_evaluator())}
    log("staged contexts: " + ", ".join(f"{k} {v['files']} files" for k, v in contexts.items()))

    log("building images (docker compose build; wheels from the local wheelhouse only; "
        "Workshop 7 npm deps from its lockfile)")
    compose("--profile", "acceptance", "build", "runner", "review", "ingress", "acceptance",
            "projects", "ide", "preview", "evaluator")

    starters = json.loads(in_image(IMAGES["projects"], "python", "-I", "-c",
                                   STARTER_COMMIT_CODE).splitlines()[-1])
    evaluator = json.loads(in_image(IMAGES["evaluator"], "python", "-I", "-c",
                                    EVALUATOR_CODE).splitlines()[-1])
    if evaluator["hash_mismatch"]:
        raise SystemExit("prepare: hash-locked Workshop 7 files differ inside the evaluator "
                         f"image: {evaluator['hash_mismatch']}")
    if (evaluator["vally"], evaluator["vally_cli"]) != ("0.20.0", "0.20.0"):
        raise SystemExit(f"prepare: Vally must be 0.20.0, found {evaluator['vally']}")

    exercises = json.loads(in_image(IMAGES["runner"], "/opt/venv/bin/python", "-I", "-c",
                                    STARTER_CODE))
    hub = run(["docker", "run", "--rm", "--pull", "never", "--network", "none", "--user",
               "65534:65534", "--entrypoint", "/opt/webui-venv/bin/python", IMAGES["review"],
               "-I", "/opt/studio/ux-workspace/hub/hub_sidecar.py", "--check"],
              capture=True, check=False)
    extensions = json.loads(in_image(IMAGES["review"], "/opt/webui-venv/bin/python", "-I", "-c",
                                     EXT_CODE))
    if hub.returncode != 0:
        print(hub.stdout)
        raise SystemExit("prepare: Hub --check failed inside the review image")

    images = {}
    for name, ref in IMAGES.items():
        info = image_inspect(ref)
        images[name] = {"tag": ref, "id": info["Id"], "size": info["Size"],
                        "created": info["Created"]}
    locks = {
        "workshop2_uv_lock": sha256_file(WORKSHOP2 / "uv.lock"),
        "workshop2_requirements_export": sha256_file(WHEELS / "runner" / "requirements.txt"),
        "workshop2_build_requirements": sha256_file(WHEELS / "runner" / "build-requirements.txt"),
        "webui_requirements_txt": sha256_file(WEBUI / "requirements.txt"),
        "webui_requirements_lock": sha256_file(WHEELS / "webui" / "requirements.lock.txt"),
        "acceptance_requirements": sha256_file(ACCEPTANCE_REQ),
        "workshop6_package_lock": sha256_file(WORKSHOP6 / "package-lock.json"),
        "workshop6_package_json": sha256_file(WORKSHOP6 / "package.json"),
    }
    wheels = {g: wheel_list(WHEELS / g) for g in ("runner", "webui", "acceptance")}
    seed = json.dumps([contexts, {k: v["id"] for k, v in images.items()}, exercises, starters],
                      sort_keys=True).encode()
    now = dt.datetime.now(dt.UTC)
    release_id = f"rel-{now:%Y%m%d%H%M%S}-{hashlib.sha256(seed).hexdigest()[:10]}"
    inventory = {
        "schema": 1,
        "slice": args.slice,
        "release_id": release_id,
        "created_at": now.isoformat(timespec="seconds"),
        "exercises": exercises,
        "starters": starters,
        "evaluator": evaluator,
        "images": images,
        "base_images": bases,
        "helper_image": HELPER,
        "sources": sources(),
        "locks": locks,
        "wheels": wheels,
        "npm_assets": [{k: p[k] for k in ("name", "version", "integrity", "tarball", "bytes")}
                       for p in npm_assets],
        "build_contexts": contexts,
        "hub_check": hub.stdout.strip().splitlines(),
        "extensions": extensions,
        "licenses": {"external/hermes-webui": "MIT (LICENSE shipped in the review image)",
                     "repository": "no license file present",
                     "forgejo": "GPL-3.0-or-later (upstream image used unmodified)",
                     "code-server": "MIT (upstream image, hardened by images/ide.Dockerfile)",
                     "node": "MIT (node and npm copied into the evaluator image)",
                     "workshop6_npm": "per package, node_modules/<name>/ in the evaluator image"},
        "docker": host,
    }
    RELEASE.mkdir(parents=True, exist_ok=True)
    tmp = INVENTORY.with_suffix(".tmp")
    tmp.write_text(json.dumps(inventory, indent=2) + "\n", encoding="utf-8", newline="\n")
    os.replace(tmp, INVENTORY)

    log(f"release {release_id}")
    for ex_id, ex in exercises.items():
        log(f"  {ex_id}: {ex['starter_revision']} ({ex['starter_files']} files)")
    for name, img in images.items():
        log(f"  {img['tag']}  {img['id'][:19]}  {img['size'] / 1e6:.0f} MB")
    log(f"  extensions: {', '.join(e['id'] for e in extensions)}")
    for sid, st in starters.items():
        log(f"  starter {sid}: commit {st['starter_commit']} (tree {st['tree_sha256'][:12]})")
    log(f"  evaluator: node {evaluator['node']}, npm {evaluator['npm']}, "
        f"Vally {evaluator['vally']}, {len(evaluator['hash_locked'])} hash-locked files intact")
    for ref, base in bases.items():
        log(f"  base {ref.split('@')[0]}  {base['digest']}")
    log(f"inventory: {rel(INVENTORY)}")
    log("next: python ux-workspace/studio/scripts/preflight.py")
    return 0


if __name__ == "__main__":
    sys.exit(main())
