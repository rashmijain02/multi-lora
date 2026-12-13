# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""Smoke run: convert a 20-ticket helpdesk sample with a real generator LM (not run by tests).

Builds a throwaway runtime home and authorization config in a temporary folder, then walks the
same governed route an owner uses, in process, with simulated operator names:

1. a dedicated account ``ro-helpdesk-smoke`` is pinned with ``fictional_demo: false``;
2. the flag is set through the existing two-operator re-pin (operator A proposes, operator B
   confirms), which is what unlocks ``REAL_CONVERSION_LOCKED`` for that account only;
3. a 20-ticket sample of the downloaded CSV is prepared (``prepare_hf_tickets.prepare``) and
   imported without a declaration (real input, quarantined);
4. ``split --domain helpdesk --generator-lm <name>`` (the LM is frozen with the split), then
   ``convert --scope development``, which uses the frozen LM (resolved through
   ``replyops.dspy_program.production_lm``);
5. optionally ``approve-conversion`` by operator B (``--approve``).

Only enum specs and a per-case nonce are sent to the generator LM; nothing from the tickets.
Output is metadata only (counts, gate codes, LM id, network flag, call counts); no ticket or
generated text is printed. The temporary folder is deleted unless ``--keep``.

Run from ``workshops/090-prompt-evolution-lab`` with the LiteLLM proxy running and the
``litellm/<model>`` factory registered in ``replyops.dspy_program`` (other branch)::

    uv run python scripts/smoke_helpdesk_generation.py --generator-lm litellm/<model>

``--generator-lm fake`` runs the same route offline.
"""

from __future__ import annotations

import argparse
import csv
import importlib.util
import io
import json
import shutil
import sys
import tempfile
from pathlib import Path

LAB = Path(__file__).resolve().parents[1]
if str(LAB) not in sys.path:
    sys.path.insert(0, str(LAB))

from replyops import conversion  # noqa: E402
from replyops.errors import ReplyOpsError  # noqa: E402
from replyops.mapping import FieldMapping  # noqa: E402
from replyops.registry import Workspace  # noqa: E402
from replyops.service import import_file  # noqa: E402

ACCOUNT = "ro-helpdesk-smoke"
OPERATOR_A, OPERATOR_B = "smoke-operator-a", "smoke-operator-b"


def _adapter():
    spec = importlib.util.spec_from_file_location(
        "prepare_hf_tickets", Path(__file__).resolve().parent / "prepare_hf_tickets.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _write_config(config: Path, owner: str, fictional_demo: bool) -> None:
    accounts = {"version": f"smoke-{int(fictional_demo)}", "accounts": {ACCOUNT: {
        "enabled": True, "hermes_profile": "ro-helpdesk-smoke", "fictional_demo": fictional_demo,
        "owned_addresses": [owner], "tools": []}}}
    (config / "accounts.json").write_text(json.dumps(accounts), encoding="utf-8")
    (config / "operators.json").write_text(json.dumps(
        {"operators": {OPERATOR_A: [ACCOUNT], OPERATOR_B: [ACCOUNT]}}), encoding="utf-8")


def run(args: argparse.Namespace, root: Path) -> dict:
    adapter = _adapter()
    config, home = root / "config", root / "home"
    config.mkdir()
    _write_config(config, adapter.OWNER, fictional_demo=False)
    Workspace.open(home, config).close()  # first open pins the locked config
    _write_config(config, adapter.OWNER, fictional_demo=True)
    pins = []
    for operator in (OPERATOR_A, OPERATOR_B):  # two-operator flip of fictional_demo
        ws = Workspace.open(home, config, verify_config=False)
        try:
            pins.append(ws.repin_config(operator, ws.config_digest).get("pinned"))
        finally:
            ws.close()
    data = args.input.read_bytes()
    rows = csv.DictReader(io.StringIO(data.decode("utf-8-sig"), newline=""))
    prepared = adapter.prepare(rows, sample=args.sample, seed=args.seed)
    ws = Workspace.open(home, config)
    try:
        receipt = import_file(ws, principal=OPERATOR_A, account_id=ACCOUNT,
                              data=prepared["csv"],
                              mapping=FieldMapping.from_dict(prepared["mapping"]))
        dataset = receipt["dataset_id"]
        split = conversion.assign_split(ws, principal=OPERATOR_A, account_id=ACCOUNT,
                                        import_id=dataset, domain="helpdesk",
                                        generator_lm=args.generator_lm)
        out = {"repin_pinned": pins, "imported": receipt["record_count"],
               "split_counts": split["counts"]}
        try:
            converted = conversion.convert(
                ws, principal=OPERATOR_A, account_id=ACCOUNT, import_id=dataset,
                scope="development", labels=prepared["labels"])  # the frozen generator LM
        except ReplyOpsError as exc:
            report = (exc.details or {}).get("report") or {}
            return {**out, "ok": False, "error": exc.code,
                    "gates": report.get("gates"), "generator": report.get("generator")}
        out.update({k: converted.get(k) for k in ("families", "gates", "budget", "generator",
                                                   "case_count", "complete")})
        if args.approve:
            approved = conversion.approve_conversion(
                ws, principal=OPERATOR_B, account_id=ACCOUNT,
                conversion_id=converted["conversion_id"],
                confirm_digest=converted["records_digest"], accept_incomplete=True)
            out["approved_stage"] = approved["stage"]
        return {"ok": True, **out}
    finally:
        ws.close()


def main(argv: list[str] | None = None) -> int:
    adapter = _adapter()
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--generator-lm", required=True,
                        help="'fake' or a configured LM name, e.g. litellm/<model>")
    parser.add_argument("--input", type=Path, default=adapter.DATASET_DIR / adapter.DEFAULT_FILE)
    parser.add_argument("--sample", type=int, default=20)
    parser.add_argument("--seed", type=int, default=20261205)
    parser.add_argument("--approve", action="store_true",
                        help="Also approve the candidate as the second simulated operator")
    parser.add_argument("--keep", action="store_true", help="Keep the temporary home")
    args = parser.parse_args(argv)
    root = Path(tempfile.mkdtemp(prefix="replyops-helpdesk-smoke-"))
    try:
        result = run(args, root)
    finally:
        if not args.keep:
            shutil.rmtree(root, ignore_errors=True)
    if args.keep:
        result["kept_home"] = root.name
    print(json.dumps(result, indent=2, default=str))
    return 0 if result.get("ok") else 2


if __name__ == "__main__":
    sys.exit(main())
