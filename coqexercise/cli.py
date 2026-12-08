"""Command line interface for the Coq Exercise Lab.

Subcommands:
  scan   - separate executable sentences from comment/string mentions in a .v file
  run    - run one JSON scenario in a persistent coqtop and print the JSON report
  verify - full acceptance: coqc compile + lexer + scenarios + latency + evidence
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .classify import ExerciseLab, load_scenario
from .lexer import scan_file
from .verify import run_verification


def _cmd_scan(args: argparse.Namespace) -> int:
    source = scan_file(args.file)
    payload = {
        "file": str(args.file),
        "executable_sentences": [
            {"line": sentence.line, "text": sentence.text}
            for sentence in source.sentences
        ],
        "comment_or_string_mentions": [
            {"line": mention.line, "kind": mention.kind, "text": mention.text}
            for mention in source.mentions
        ],
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    print(f"# {args.file}")
    print(f"executable sentences: {len(source.sentences)}")
    for sentence in source.sentences:
        first = sentence.text.splitlines()[0][:100]
        print(f"  L{sentence.line:<4} {first}")
    print(f"\ncomment/string mentions (never executed): {len(source.mentions)}")
    for mention in source.mentions:
        print(f"  L{mention.line:<4} [{mention.kind:<7}] {mention.text[:100]}")
    return 0


def _cmd_run(args: argparse.Namespace) -> int:
    spec = load_scenario(args.scenario)
    with ExerciseLab(timeout=args.timeout) as lab:
        report = lab.run_scenario(spec)
        if args.latency:
            lab.latency_probe(args.latency)
    print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
    return 0 if report.passed else 2


def _cmd_verify(args: argparse.Namespace) -> int:
    result = run_verification(
        root=args.root,
        evidence_dir=args.evidence_dir,
        latency_queries=args.latency,
    )
    print(f"report JSON: {Path(result.evidence_dir) / 'exercise_report.json'}")
    print(f"evidence MD: {Path(result.evidence_dir) / 'EXERCISE_EVIDENCE.md'}")
    for check in result.checks:
        print(("PASS" if check["ok"] else "FAIL"), check["name"], "-", check["detail"][:160])
    print("OVERALL:", "PASS" if result.passed else "FAIL")
    return 0 if result.passed else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="coqexercise", description="Coq exercise command classifier")
    sub = parser.add_subparsers(dest="command", required=True)

    scan = sub.add_parser("scan", help="distinguish executable sentences from comment/string mentions")
    scan.add_argument("file")
    scan.add_argument("--json", action="store_true")
    scan.set_defaults(func=_cmd_scan)

    run = sub.add_parser("run", help="run a JSON scenario and print the classification report")
    run.add_argument("scenario")
    run.add_argument("--timeout", type=float, default=45.0)
    run.add_argument("--latency", type=int, default=0, help="append N short latency queries")
    run.set_defaults(func=_cmd_run)

    verify = sub.add_parser("verify", help="full acceptance and write exercise_evidence/")
    verify.add_argument("--root", default=None)
    verify.add_argument("--evidence-dir", default=None)
    verify.add_argument("--latency", type=int, default=16)
    verify.set_defaults(func=_cmd_verify)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except FileNotFoundError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
