"""Isolation probes run INSIDE a Studio container (quickstart steps 13 and 16).

Stdlib only. The host wrapper pipes this file to the container's Python:

    docker compose exec -T review python -I - egress < probe_egress.py
    docker compose exec -T review python -I - sidecar-noauth < probe_egress.py

It prints one JSON object on stdout and always exits 0; the acceptance test judges the result.

Modes
  egress          DNS lookup of a public name, TCP connect to a public address, and loopback
                  mail listeners (SMTP/IMAP/JMAP). Every one of them is expected to FAIL.
  sidecar-noauth  GET each review sidecar on its loopback port without the token-v1 header.
                  Each is expected to answer 401.
  reach HOST:PORT ...
                  (slice B, B22) TCP connect to each named stack service, e.g. from the IDE's
                  network namespace to forgejo:3000 runner:8780 projects:8781. Every one is
                  expected to FAIL (name not resolvable or connection refused).
"""

from __future__ import annotations

import http.client
import json
import socket
import sys

PUBLIC_NAME = "example.com"
PUBLIC_TCP = [("1.1.1.1", 443), ("8.8.8.8", 53)]
MAIL_PORTS = {"smtp": [25, 587, 2525], "imap": [143, 993, 1143], "jmap": [8088]}
SIDECARS = {"personadesk": (8765, "/v1/queue"), "workshop-hub": (8766, "/v1/workshops"),
            "aetherworks-studio": (8767, "/v1/catalog")}
TIMEOUT = 3.0


def dns(name: str) -> dict:
    try:
        addrs = sorted({a[4][0] for a in socket.getaddrinfo(name, 443)})
        return {"target": name, "reached": True, "detail": f"resolved {len(addrs)} address(es)"}
    except OSError as exc:
        return {"target": name, "reached": False, "detail": type(exc).__name__}


def tcp(host: str, port: int) -> dict:
    try:
        with socket.create_connection((host, port), timeout=TIMEOUT):
            return {"target": f"{host}:{port}", "reached": True, "detail": "connected"}
    except OSError as exc:
        return {"target": f"{host}:{port}", "reached": False, "detail": type(exc).__name__}


def egress() -> dict:
    out = {"dns": dns(PUBLIC_NAME), "tcp": [tcp(h, p) for h, p in PUBLIC_TCP], "mail": []}
    for proto, ports in MAIL_PORTS.items():
        for port in ports:
            res = tcp("127.0.0.1", port)
            res["protocol"] = proto
            out["mail"].append(res)
    out["egress_blocked"] = not out["dns"]["reached"] and not any(t["reached"] for t in out["tcp"])
    out["no_mail_listener"] = not any(m["reached"] for m in out["mail"])
    return out


def sidecar_noauth() -> dict:
    out = {}
    for ext_id, (port, path) in SIDECARS.items():
        try:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=TIMEOUT)
            conn.request("GET", path)
            resp = conn.getresponse()
            resp.read()
            out[ext_id] = {"status": resp.status}
            conn.close()
        except OSError as exc:
            out[ext_id] = {"status": None, "detail": type(exc).__name__}
    return out


def main(argv: list[str]) -> int:
    mode = argv[0] if argv else "egress"
    result = {"mode": mode, "hostname": socket.gethostname()}
    if mode == "egress":
        result.update(egress())
    elif mode == "sidecar-noauth":
        result["sidecars"] = sidecar_noauth()
    elif mode == "reach":
        result["targets"] = []
        for spec in argv[1:]:
            host, _, port = spec.rpartition(":")
            result["targets"].append(tcp(host, int(port)) if port.isdigit() and host
                                     else {"target": spec, "reached": None, "detail": "bad spec"})
    else:
        result["error"] = "unknown mode"
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
