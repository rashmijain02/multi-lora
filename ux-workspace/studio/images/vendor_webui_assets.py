"""Vendor WebUI's CDN assets into the review image (build step; stdlib only).

Hermes WebUI core loads a few third-party browser assets from ``https://cdn.jsdelivr.net/npm/``
(xterm, its fit and web-links addons, prismjs, pdfjs-dist, mermaid). The Studio runs offline
and its review container has no egress, so the image serves them itself. The WebUI source tree
is not edited: only the image's copies are changed, at build time.

    python -I vendor_webui_assets.py <vendor-dir> <webui-root>

<vendor-dir> holds ``manifest.json`` and the npm tarballs that ``scripts/prepare.py`` fetched
from the npm registry and verified against the registry's ``dist.integrity`` (sha512). This
script:
  1. re-verifies each tarball's sha512 integrity;
  2. extracts the allowlisted subpaths (plus LICENSE and package.json) of each package to
     ``static/vendor/npm/<pkg>@<version>/...``, mirroring the jsdelivr path layout;
  3. rewrites the jsdelivr prefix to that local path in static/index.html (relative to the
     page's <base>), static/boot.js and static/ui.js (absolute, from ``document.baseURI``; the
     PDF.js import runs inside a blob: module where relative URLs do not resolve), and the
     terminal.js load-failure message;
  4. verifies every SRI ``integrity`` value that now points at a vendored file against the
     local bytes (the browser enforces the same check at load time);
  5. fails if any ``cdn.jsdelivr.net``, ``unpkg`` or ``cdnjs`` reference remains in static/ or
     extensions/ (third-party bundle files under static/vendor/npm included).
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import sys
import tarfile
from pathlib import Path, PurePosixPath

CDN = "https://cdn.jsdelivr.net/npm/"
LOCAL_HTML = "static/vendor/npm/"
LOCAL_JS = "new URL('static/vendor/npm/',document.baseURI).href+'"
FORBIDDEN = re.compile(r"cdn\.jsdelivr\.net|unpkg\.com|unpkg\b|cdnjs", re.IGNORECASE)
TEXT_SUFFIXES = {".js", ".mjs", ".css", ".html", ".json", ".svg", ".txt", ".md", ".map"}
REWRITES = {
    # file: (old, new, expected minimum count)
    "static/index.html": [(CDN, LOCAL_HTML, 7)],
    "static/boot.js": [("'" + CDN, LOCAL_JS, 2)],
    "static/ui.js": [("'" + CDN, LOCAL_JS, 3)],
    "static/terminal.js": [("Check network access to cdn.jsdelivr.net.",
                            "Check the vendored assets under static/vendor/npm/.", 1)],
}


def fail(msg: str) -> None:
    print(f"vendor: FAIL {msg}", file=sys.stderr)
    raise SystemExit(1)


def verify_integrity(path: Path, integrity: str) -> None:
    algo, _, b64 = integrity.partition("-")
    if algo != "sha512":
        fail(f"{path.name}: unsupported integrity {algo}")
    digest = base64.b64encode(hashlib.sha512(path.read_bytes()).digest()).decode()
    if digest != b64:
        fail(f"{path.name}: sha512 integrity mismatch")


def extract(tgz: Path, dest: Path, include: list[str]) -> int:
    count = 0
    with tarfile.open(tgz, "r:gz") as tar:
        for member in tar.getmembers():
            if not member.isfile():
                continue
            parts = PurePosixPath(member.name).parts
            if len(parts) < 2 or any(p in ("", ".", "..") for p in parts):
                continue
            inner = "/".join(parts[1:])  # strip the tarball's top folder ("package/")
            keep = inner in ("package.json",) or parts[1].upper().startswith("LICENSE") or any(
                inner == inc or inner.startswith(inc.rstrip("/") + "/") for inc in include)
            if not keep:
                continue
            target = dest / inner
            target.parent.mkdir(parents=True, exist_ok=True)
            with tar.extractfile(member) as src:  # type: ignore[union-attr]
                target.write_bytes(src.read())
            count += 1
    return count


def sri_ok(root: Path, url: str, integrity: str) -> bool:
    algo, _, b64 = integrity.partition("-")
    path = root / url if url.startswith(LOCAL_HTML) else None
    if path is None or not path.is_file():
        fail(f"SRI target missing for {url}")
    digest = base64.b64encode(hashlib.new(algo, path.read_bytes()).digest()).decode()
    return digest == b64


def main(vendor_dir: str, webui_root: str) -> int:
    vendor, root = Path(vendor_dir), Path(webui_root)
    manifest = json.loads((vendor / "manifest.json").read_text(encoding="utf-8"))
    for pkg in manifest["packages"]:
        tgz = vendor / pkg["file"]
        verify_integrity(tgz, pkg["integrity"])
        dest = root / "static" / "vendor" / "npm" / f"{pkg['name']}@{pkg['version']}"
        n = extract(tgz, dest, pkg["include"])
        print(f"vendor: {pkg['name']}@{pkg['version']}: {n} files, integrity ok")

    for rel, edits in REWRITES.items():
        path = root / rel
        text = path.read_bytes().decode("utf-8")  # bytes as stored (line endings kept)
        for old, new, minimum in edits:
            count = text.count(old)
            if count < minimum:
                fail(f"{rel}: expected >= {minimum} occurrence(s) of {old!r}, found {count}")
            text = text.replace(old, new)
            print(f"vendor: {rel}: rewrote {count} reference(s)")
        path.write_bytes(text.encode("utf-8"))

    index = (root / "static" / "index.html").read_text(encoding="utf-8")
    checks = re.findall(r'(?:src|href)="(static/vendor/npm/[^"]+)"[^>]*?integrity="([^"]+)"', index)
    ui = (root / "static" / "ui.js").read_text(encoding="utf-8")
    m = re.search(r"script\.src=new URL\('static/vendor/npm/',document\.baseURI\)\.href\+'"
                  r"([^']+)';\s*script\.integrity='([^']+)'", ui)
    if m:
        checks.append((LOCAL_HTML + m.group(1), m.group(2)))
    if len(checks) < 6:
        fail(f"expected at least 6 SRI-protected vendored assets, found {len(checks)}")
    for url, integrity in checks:
        if not sri_ok(root, url, integrity):
            fail(f"SRI mismatch for {url}")
    print(f"vendor: {len(checks)} SRI integrity values match the vendored bytes")

    hits = []
    for folder in ("static", "extensions"):
        for path in (root / folder).rglob("*"):
            if path.is_file() and path.suffix.lower() in TEXT_SUFFIXES:
                text = path.read_text(encoding="utf-8", errors="replace")
                for match in FORBIDDEN.finditer(text):
                    line = text.count("\n", 0, match.start()) + 1
                    hits.append(f"{path.relative_to(root).as_posix()}:{line}: {match.group(0)}")
    if hits:
        fail("CDN references remain:\n  " + "\n  ".join(hits[:40]))
    print("vendor: no cdn.jsdelivr.net / unpkg / cdnjs reference in static/ or extensions/")
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 3:
        fail("usage: vendor_webui_assets.py <vendor-dir> <webui-root>")
    sys.exit(main(sys.argv[1], sys.argv[2]))
