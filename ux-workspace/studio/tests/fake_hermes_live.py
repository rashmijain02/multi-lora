"""Test-only stand-in for the *installed* ``hermes`` CLI in live-mode runner tests (T-C05).

No network beyond the loopback fake broker the test starts, no model. It implements just the
Hermes commands the Studio runner and Workshop 2's ``scripts/setup_hermes.py`` use, against a
JSON ``config.yaml`` (JSON is valid YAML) under ``$HERMES_HOME``::

    hermes config path                         -> $HERMES_HOME/config.yaml
    hermes -p P config path                    -> profiles/P/config.yaml (exit 1 if no profile)
    hermes profile create P [--no-skills ...]  -> creates profiles/P
    hermes -p P config set KEY VALUE           -> nested key in profiles/P/config.yaml
    hermes -p P plugins enable NAME            -> plugins.enabled += NAME
    hermes -p P chat --oneshot --query-file F --format stream-json --toolsets T --max-turns N

``chat`` checks the profile is configured the way contracts §18 requires (provider custom,
base URL, model alias, ``model.api_key``, template writer, plugin linked and enabled), then for
each PersonaDesk step makes one ``POST <base_url>/chat/completions`` with
``Authorization: Bearer <model.api_key>`` and the ``model.default`` alias, and runs the real
PersonaDesk tool handlers in-process (as ``scripts/fake_hermes.py`` does), printing Hermes-style
``stream-json`` events. A non-200 model answer ends the session with an error result (a provider
error). The model's reply text may carry test directives:

    fake:writer-mismatch   after drafting, rewrite the stored draft's writer record
    fake:no-tools          end the session without calling any tool
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any


def home() -> Path:
    value = os.environ.get("HERMES_HOME")
    if not value:
        print("HERMES_HOME is not set", file=sys.stderr)
        raise SystemExit(3)
    return Path(value)


def config_file(profile: str | None) -> Path:
    if profile is None:
        return home() / "config.yaml"
    return home() / "profiles" / profile / "config.yaml"


def load(path: Path) -> dict[str, Any]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def set_key(data: dict[str, Any], key: str, value: Any) -> None:
    parts = key.split(".")
    for part in parts[:-1]:
        data = data.setdefault(part, {})
    data[parts[-1]] = value


def get_key(data: dict[str, Any], key: str) -> Any:
    for part in key.split("."):
        if not isinstance(data, dict):
            return None
        data = data.get(part)
    return data


def emit(event: dict[str, Any]) -> None:
    print(json.dumps({"timestamp": int(time.time() * 1000), **event}), flush=True)


def model_call(cfg: dict[str, Any], step: str) -> tuple[int, str]:
    model = cfg["model"]
    body = json.dumps({"model": model["default"], "messages": [
        {"role": "system", "content": "PersonaDesk worker (fake)."},
        {"role": "user", "content": f"step {step}"}]}).encode()
    req = urllib.request.Request(model["base_url"].rstrip("/") + "/chat/completions", data=body,
                                 method="POST", headers={
                                     "Authorization": f"Bearer {model['api_key']}",
                                     "Content-Type": "application/json"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=60) as resp:
            reply = json.loads(resp.read())
            return resp.status, str(reply["choices"][0]["message"]["content"])
    except urllib.error.HTTPError as exc:
        return exc.code, ""
    except (OSError, ValueError, KeyError, IndexError):
        return 599, ""


def chat(profile: str, args: list[str]) -> int:
    rest = [a for a in args if a != "--oneshot"]
    opts = dict(zip(rest[0::2], rest[1::2], strict=False))
    cfg = load(config_file(profile))
    session = f"fake-live-{os.getpid()}"
    emit({"type": "system", "subtype": "init", "model": get_key(cfg, "model.default"),
          "session_id": session})
    settings = get_key(cfg, "plugins.entries.personadesk.settings") or {}
    plugin_link = home() / "profiles" / profile / "plugins" / "personadesk"
    problems = [name for name, ok in (
        ("provider", get_key(cfg, "model.provider") == "custom"),
        ("base_url", bool(get_key(cfg, "model.base_url"))),
        ("model", bool(get_key(cfg, "model.default"))),
        ("api_key", bool(get_key(cfg, "model.api_key"))),
        ("writer", settings.get("writer_backend") == "template"),
        ("plugin_enabled", "personadesk" in (get_key(cfg, "plugins.enabled") or [])),
        ("plugin_linked", (plugin_link / "plugin.yaml").is_file()),
    ) if not ok]
    if problems:
        emit({"type": "result", "session_id": session, "exit_code": 1, "text": "",
              "error": "profile not configured: " + ",".join(problems)})
        return 1

    query = Path(opts["--query-file"]).read_text(encoding="utf-8")
    fixture_id = re.search(r"^Fixture ID: ([a-z0-9-]+)$", query, re.MULTILINE).group(1)
    token = re.search(r"^Job token: (\S+)$", query, re.MULTILINE)

    from hermes_plugin.paths import workshop_root
    from hermes_plugin.store import open_store
    from hermes_plugin.tasks import BINDING_NAME, locks_dir
    from hermes_plugin.tools import Runtime, make_handlers

    runtime = Runtime(root=workshop_root(settings.get("workshop_root")),
                      settings={"writer_backend": settings.get("writer_backend")},
                      profile_name=lambda: profile, store_factory=open_store)
    tools = make_handlers(runtime)
    grant = runtime.grant()
    directives: set[str] = set()

    def step(name: str) -> bool:
        status, text = model_call(cfg, name)
        if status != 200:
            emit({"type": "result", "session_id": session, "exit_code": 1, "text": "",
                  "error": f"provider returned HTTP {status}"})
            return False
        directives.update(re.findall(r"fake:[a-z-]+", text))
        return True

    def call(name: str, tool_args: dict[str, Any]) -> dict[str, Any]:
        emit({"type": "tool_use", "name": name, "input": tool_args})
        output = tools[name](tool_args)
        result = json.loads(output)
        emit({"type": "tool_result", "name": name, "output": output[:5000],
              "is_error": not result.get("ok", False)})
        return result

    if not step("plan"):
        return 1
    if "fake:no-tools" in directives:
        emit({"type": "result", "session_id": session, "exit_code": 0, "text": "no tools"})
        return 0
    call("pd_read_fixture", {"fixture_id": fixture_id})
    for check in grant.checks:
        if not step(f"check {check}"):
            return 1
        call("pd_run_check", {"check": check, "fixture_id": fixture_id})
    if not step("draft"):
        return 1
    draft = call("pd_draft_reply", {"fixture_id": fixture_id,
                                    "job_token": token.group(1) if token else ""})
    if not draft.get("ok"):
        emit({"type": "result", "session_id": session, "exit_code": 1, "text": "",
              "error": draft.get("message", "draft failed")})
        return 1
    if "fake:writer-mismatch" in directives:
        binding = json.loads((locks_dir(runtime.root) / BINDING_NAME).read_text(encoding="utf-8"))
        with sqlite3.connect(binding["state_db"]) as conn:
            conn.execute("UPDATE drafts SET writer = ? WHERE job_id = ?",
                         (json.dumps({"backend": "http", "adapter": "other"}),
                          binding["job_id"]))
    emit({"type": "result", "session_id": session, "exit_code": 0,
          "text": "Draft stored.", "tokens": {"input": 0, "output": 0, "total": 0}})
    return 0


def main(argv: list[str]) -> int:
    profile = None
    if argv[:1] == ["-p"]:
        profile, argv = argv[1], argv[2:]
    if argv[:2] == ["config", "path"]:
        path = config_file(profile)
        if profile is not None and not path.parent.is_dir():
            return 1
        print(path)
        return 0
    if argv[:2] == ["profile", "create"]:
        target = home() / "profiles" / argv[2]
        target.mkdir(parents=True, exist_ok=True)
        (target / "config.yaml").write_text("{}", encoding="utf-8")
        return 0
    if argv[:2] == ["config", "set"] and profile is not None:
        path = config_file(profile)
        data = load(path)
        set_key(data, argv[2], argv[3])
        path.write_text(json.dumps(data), encoding="utf-8")
        print(f"Set {argv[2]}")  # never echoes the value
        return 0
    if argv[:2] == ["plugins", "enable"] and profile is not None:
        path = config_file(profile)
        data = load(path)
        enabled = get_key(data, "plugins.enabled") or []
        set_key(data, "plugins.enabled", sorted({*enabled, argv[2]}))
        path.write_text(json.dumps(data), encoding="utf-8")
        return 0
    if argv[:1] == ["chat"] and profile is not None:
        return chat(profile, argv[1:])
    print(f"fake hermes: unsupported command {argv[:3]}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
