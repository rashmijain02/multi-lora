"""``vrl intake measure``: opt-in live measurement against a vLLM server (live_measure.py)."""

from __future__ import annotations

import argparse
import json

from . import live_measure as lm
from .store import TIERS


def _rel(path) -> str:
    return lm._rel(path)


def cmd_measure(args: argparse.Namespace) -> int:
    options = lm.Options(
        tier=args.tier, sample=args.sample, seed=args.seed, approve_live=args.approve_live,
        base_url=args.base_url, model=args.model, key_file=args.key_file,
        env_file=args.env_file, concurrency=args.concurrency, max_tokens=args.max_tokens,
        out=args.out, experiments=args.experiments, store=args.store,
        mini_store=args.mini_store, retry_backoff=args.retry_backoff)
    secrets = [p for p in (args.key_file, args.env_file) if p]
    redact = lm.Redactor(secrets)
    try:
        report, paths, code = lm.run(options, out=lambda text: print(redact(text)))
    except lm.LiveError as exc:
        message = redact(exc)
        try:
            message = lm.Redactor([lm.resolve_key(key_file=args.key_file,
                                                  env_file=args.env_file)])(message)
        except lm.LiveError:
            pass
        if args.json:
            print(json.dumps({"error": message}))
        else:
            print(f"error: {message}")
        return 2
    if args.json:
        print(json.dumps({"status": report["status"], "summary": report["summary"],
                          "reports": {k: _rel(v) for k, v in paths.items()}}, indent=2))
    else:
        for line in report["summary"]:
            print(f"- {line}")
        print(f"{report['status'].upper()}; reports: "
              + ", ".join(_rel(p) for p in paths.values()))
    return code


def register(groups: dict) -> None:
    p = groups["intake"].add_parser(
        "measure", help="Opt-in live measurement (tokens, latency, pure-LLM triage) on vLLM.")
    p.add_argument("--tier", choices=TIERS, default="mini")
    p.add_argument("--sample", type=int, default=None,
                   help=f"Tokens-experiment sample size (default {lm.DEFAULT_SAMPLE} for corpus "
                        "tiers, every message for mini).")
    p.add_argument("--seed", type=int, default=lm.DEFAULT_SEED)
    p.add_argument("--approve-live", action="store_true",
                   help="Required: confirms the data-scope disclosure.")
    p.add_argument("--base-url", help=f"Server URL, with or without /v1 (default "
                                      f"{lm.BASE_ENV} or {lm.DEFAULT_BASE_URL}).")
    p.add_argument("--model", help=f"Model id (default {lm.PREFERRED_MODEL} when served, "
                                   "else the single served model).")
    p.add_argument("--key-file", help="File whose first line is the API key.")
    p.add_argument("--env-file", help=f"Dotenv file; only its {lm.DOTENV_KEY}= line is read.")
    p.add_argument("--concurrency", type=int, default=lm.DEFAULT_CONCURRENCY,
                   help=f"Parallel requests, 1 to {lm.MAX_CONCURRENCY}.")
    p.add_argument("--max-tokens", type=int, default=lm.DEFAULT_MAX_TOKENS,
                   help="max_tokens of each triage call.")
    p.add_argument("--out", help="Report folder (default artifacts/intake/<tier>/reports/).")
    p.add_argument("--experiments", choices=lm.EXPERIMENTS, default="all")
    p.add_argument("--json", action="store_true")
    p.add_argument("--store", help=argparse.SUPPRESS)
    p.add_argument("--mini-store", help=argparse.SUPPRESS)
    p.add_argument("--retry-backoff", type=float, default=1.0, help=argparse.SUPPRESS)
    p.set_defaults(func=cmd_measure)
