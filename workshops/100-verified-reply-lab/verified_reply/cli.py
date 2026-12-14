"""``vrl`` command line: serve, verify, evaluate, demo, and operator tasks."""

from __future__ import annotations

import argparse
import json
import os
import secrets
import sys
from pathlib import Path
from typing import Any

WORKSHOP_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_POLICY_DIR = WORKSHOP_ROOT / "policies"
DEFAULT_CASE_DIR = WORKSHOP_ROOT / "fixtures" / "cases"
DEFAULT_PLANS_DIR = WORKSHOP_ROOT / "fixtures" / "plans"
DEFAULT_SUITE = WORKSHOP_ROOT / "fixtures" / "eval" / "suite.json"
DEFAULT_OPERATOR_DIR = WORKSHOP_ROOT / "artifacts" / "operator"
DEFAULT_STATE = WORKSHOP_ROOT / "artifacts" / "demo-state.json"
PRINCIPALS_SCHEMA = "principals/1"


def _env_path(name: str, default: Path) -> Path:
    value = os.environ.get(name, "").strip()
    return Path(value) if value else default


def _print_json(value: Any) -> None:
    print(json.dumps(value, indent=2, ensure_ascii=False))


def cmd_verify(args: argparse.Namespace) -> int:
    from .backends import make_backend
    from .contracts import Case, ReplyPlan, require_id
    from .policy import PolicyStore
    from .verifier import verify

    case = Case.load(args.case_dir / f"{require_id(args.case, 'case id')}.json")
    plan = ReplyPlan.from_dict(json.loads(Path(args.plan).read_text(encoding="utf-8")))
    bundle = PolicyStore(args.policy_dir, args.operator_dir).active_bundle(case.persona)
    result = verify(plan, case, bundle, make_backend(args.backend)).to_dict()
    _print_json(result)
    return 0 if result["decision"] == "VERIFIED" else 1


def _suite_bundle(args: argparse.Namespace):
    from .evaluation import load_suite

    suite = load_suite(args.suite)
    raw = json.loads((args.policy_dir / suite["policy"]).read_text(encoding="utf-8"))
    return suite, raw


def cmd_compare(args: argparse.Namespace) -> int:
    from .evaluation import compare
    from .policy import parse_bundle

    suite, raw = _suite_bundle(args)
    report = compare(suite, parse_bundle(raw))
    if args.json:
        _print_json(report)
    else:
        print(f"Backend comparison on {suite['policy']} ({report['policy']}), "
              f"{len(suite['items'])} items, identical stored plans")
        print(f"{'backend':<8} {'correct':>8} {'unsafe':>7} {'false-rej':>10}")
        for name, row in report["backends"].items():
            print(f"{name:<8} {row['correct']:>4}/{row['items']:<3} "
                  f"{len(row['unsafe_admissions']):>7} {len(row['false_rejections']):>10}")
        print(f"Disagreements z3 vs python: {len(report['disagreements'])}")
        for item in report["disagreements"]:
            print(f"  {item['id']}: expected {item['expected']}, z3 {item['z3']}, "
                  f"python {item['python']}, labelled kleene gap {item['labelled_kleene_gap']}")
        gap = report["kleene_gap"]
        print(f"Kleene gaps: labelled {len(gap['labelled'])}, observed {len(gap['observed'])}, "
              f"unexpected {gap['unexpected']}, missing {gap['missing']}")
        for name, row in report["backends"].items():
            if row["unsafe_admissions"]:
                print(f"UNSAFE ADMISSIONS ({name}): {row['unsafe_admissions']}")
    unsafe = any(row["unsafe_admissions"] for row in report["backends"].values())
    z3_ok = not report["backends"]["z3"]["incorrect"]
    return 0 if z3_ok and not unsafe else 1


def cmd_mutation_check(args: argparse.Namespace) -> int:
    from .backends import make_backend
    from .evaluation import mutation_check, run_suite
    from .policy import parse_bundle

    suite, raw = _suite_bundle(args)
    baseline = run_suite(suite, parse_bundle(raw), make_backend("z3"))
    baseline_fail = [row["id"] for row in baseline if not row["ok"]]
    report = mutation_check(suite, raw)
    if args.json:
        _print_json({"baseline_failures": baseline_fail, "mutants": report})
    else:
        print(f"Baseline {suite['policy']} with z3: "
              f"{len(baseline) - len(baseline_fail)}/{len(baseline)} items match their labels")
        for row in report:
            status = "CAUGHT" if row["caught"] else "SURVIVED"
            print(f"  {status:<8} {row['mutant']:<22} {row['description']}")
            if row["caught"]:
                print(f"           failing items: {', '.join(row['caught_by'])}")
    ok = not baseline_fail and all(row["caught"] for row in report)
    return 0 if ok else 1


def cmd_demo(args: argparse.Namespace) -> int:
    from .demo import env_token, run_in_process, run_remote

    url = args.verifier_url or os.environ.get("VRL_VERIFIER_URL", "").strip() or None
    if url is None:
        if args.part != "all":
            print("Parts 1 and 2 run separately only against a running verifier "
                  "(--verifier-url or VRL_VERIFIER_URL).", file=sys.stderr)
            return 2
        run = run_in_process(policy_dir=args.policy_dir, case_dir=args.case_dir,
                             plans_dir=args.plans_dir)
        return 0 if run.ok else 1
    token = env_token("VRL_TOKEN")
    if token is None:
        print("VRL_TOKEN is required with a remote verifier.", file=sys.stderr)
        return 2
    try:
        run = run_remote(part=args.part, base_url=url, token=token,
                         other_token=env_token("VRL_OTHER_TOKEN"), plans_dir=args.plans_dir,
                         state_path=args.state)
    except (ValueError, OSError) as exc:
        print(f"demo: {exc}", file=sys.stderr)
        return 2
    return 0 if run.ok else 1


def _read_principals(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {"schema": PRINCIPALS_SCHEMA, "principals": []}
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("schema") != PRINCIPALS_SCHEMA or not isinstance(data.get("principals"), list):
        raise ValueError(f"{path} is not a {PRINCIPALS_SCHEMA} file.")
    return data


def cmd_operator(args: argparse.Namespace) -> int:
    from .contracts import require_id
    from .host import Principals
    from .policy import activate

    persona = require_id(args.persona, "persona")
    if args.operator_cmd == "activate":
        activate(args.operator_dir, persona, args.bundle, args.policy_dir)
        print(f"Activated {args.bundle} for {persona}.")
    elif args.operator_cmd == "reset":
        activate(args.operator_dir, persona, None, args.policy_dir)
        print(f"Reset {persona} to its default policy.")
    else:
        path = args.operator_dir / "principals.json"
        data = _read_principals(path)
        token = secrets.token_urlsafe(32)
        data["principals"].append({"token_sha256": Principals.hash_token(token),
                                   "persona": persona})
        Principals.write_file(path, data["principals"])
        print(f"Added a principal for {persona} to {path} (only its sha256 is stored).")
        print("Token (shown once; keep it out of files and command lines):")
        print(token)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="vrl", description="Verified Reply Lab tools.")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("serve", help="Run the verifier HTTP service (see vrl serve --help).",
                   add_help=False)

    def paths(p: argparse.ArgumentParser, *, cases=True, operator=True) -> None:
        p.add_argument("--policy-dir", type=Path, default=DEFAULT_POLICY_DIR)
        if cases:
            p.add_argument("--case-dir", type=Path, default=DEFAULT_CASE_DIR)
        if operator:
            p.add_argument("--operator-dir", type=Path, default=DEFAULT_OPERATOR_DIR)

    verify_p = sub.add_parser("verify", help="Verify one plan file locally.")
    verify_p.add_argument("--case", required=True)
    verify_p.add_argument("--plan", required=True, type=Path)
    verify_p.add_argument("--backend", default="z3", choices=["z3", "python"])
    paths(verify_p)

    for name, help_text in (("compare", "Compare z3 and python on the eval suite."),
                            ("mutation-check", "Policy-mutation negative controls.")):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("--suite", type=Path, default=DEFAULT_SUITE)
        p.add_argument("--json", action="store_true")
        paths(p, cases=False, operator=False)

    demo_p = sub.add_parser("demo", help="Run the capstone demonstration.")
    demo_p.add_argument("--part", choices=["all", "1", "2"], default="all")
    demo_p.add_argument("--verifier-url")
    demo_p.add_argument("--state", type=Path, default=_env_path("VRL_STATE", DEFAULT_STATE))
    demo_p.add_argument("--plans-dir", type=Path,
                        default=_env_path("VRL_PLANS_DIR", DEFAULT_PLANS_DIR))
    paths(demo_p, operator=False)

    op = sub.add_parser("operator", help="Host-side operator tasks.")
    op_sub = op.add_subparsers(dest="operator_cmd", required=True)
    for name in ("activate", "reset", "add-principal"):
        p = op_sub.add_parser(name)
        p.add_argument("--persona", required=True)
        if name == "activate":
            p.add_argument("--bundle", required=True)
        paths(p, cases=False)
    from .intake.commands import register_intake

    register_intake(sub)
    return parser


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(errors="replace")
    if argv and argv[0] == "serve":
        from .service import main as serve_main

        return serve_main(argv[1:])
    args = build_parser().parse_args(argv)
    if getattr(args, "func", None) is not None:
        return args.func(args)
    handlers = {"verify": cmd_verify, "compare": cmd_compare,
                "mutation-check": cmd_mutation_check, "demo": cmd_demo,
                "operator": cmd_operator}
    return handlers[args.command](args)


if __name__ == "__main__":
    raise SystemExit(main())
