"""End-to-end acceptance demo for CoqPyt section export contracts.

Two backends exercise the same exercise fixture:

* ``lsp`` uses :class:`coqpyt.coq.sections.SectionContractInspector` against
  a real coq-lsp session and drives close / undo-close / replay navigation.
* ``coqc`` replays the three section states with the Coq compiler and parses
  the real ``Print`` output with the same parser functions. This backend is
  useful on hosts where coq-lsp is not installed.

Both backends check that the first lemma keeps its original contract, that the
extra-hypothesis variant is identified as requiring one more argument, and that
the same declaration name in an independent module stays isolated.
"""

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from coqpyt.coq.sections import (  # noqa: E402
    SectionContractInspector,
    check_contract_arguments,
    compare_contracts,
    parse_lambda_binders,
    parse_used_section_variables,
)

MAIN = ROOT / "coqpyt" / "tests" / "resources" / "test_section_closure.v"
OTHER = ROOT / "coqpyt" / "tests" / "resources" / "test_section_closure_other.v"

EXTERNAL_CONDITIONS = [
    "A",
    "relation",
    "predicate",
    "preserves_rule",
    "x",
    "y",
    "edge",
    "h_predicate",
]
ALIASES = {"inner_preserves": "preserves_rule"}

MARKER = "SECTION_CONTRACT_ACCEPTANCE_OK"

OPEN_BINDERS = ["x", "y", "edge", "h_predicate"]
OPEN_USED = ["A", "relation", "predicate", "inner_preserves"]
INNER_CLOSED_BINDERS = ["inner_preserves", "x", "y", "edge", "h_predicate"]
INNER_CLOSED_USED = ["A", "relation", "predicate"]
FULL_BINDERS = [
    "A",
    "relation",
    "predicate",
    "inner_preserves",
    "x",
    "y",
    "edge",
    "h_predicate",
]
EXTRA_FULL_BINDERS = [
    "A",
    "relation",
    "predicate",
    "inner_preserves",
    "inner_extra_fact",
    "x",
    "y",
    "edge",
    "h_predicate",
]
MODULE_BINDERS = ["A", "relation", "predicate", "other_preserves", "x", "y"]

POSITIVE_DOWNSTREAM = """Require Import section_contract_main.

Section DownstreamOriginalContract.
  Variable A : Type.
  Variable relation : A -> A -> Prop.
  Variable predicate : A -> Prop.
  Hypothesis preserves_rule :
    forall (R : A -> A -> Prop) (x y : A),
      R x y -> predicate x -> predicate y.

  Lemma downstream_uses_first (x y : A)
      (edge : relation x y) (h_predicate : predicate x) : predicate y.
  Proof.
    exact (relation_preserve A relation predicate preserves_rule
             x y edge h_predicate).
  Qed.
End DownstreamOriginalContract.
"""

NEGATIVE_DOWNSTREAM = """Require Import section_contract_main.

Section DownstreamExtraContract.
  Variable A : Type.
  Variable relation : A -> A -> Prop.
  Variable predicate : A -> Prop.
  Hypothesis preserves_rule :
    forall (R : A -> A -> Prop) (x y : A),
      R x y -> predicate x -> predicate y.

  Lemma downstream_rejects_extra (x y : A)
      (edge : relation x y) (h_predicate : predicate x) : predicate y.
  Proof.
    exact (relation_preserve_with_extra A relation predicate preserves_rule
             x y edge h_predicate).
  Qed.
End DownstreamExtraContract.
"""


def run_coqc(args):
    result = subprocess.run(
        ["coqc", "-q", *[str(argument) for argument in args]],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=180,
    )
    output = (result.stdout or "") + "\n" + (result.stderr or "")
    return result.returncode, output


def state_probe(source: str, state: str, with_extra: bool = False) -> str:
    inner_end = "  End InnerRelation."
    if state == "open":
        prefix = source[: source.index(inner_end)]
    elif state == "inner_closed":
        prefix = source[: source.index(inner_end) + len(inner_end)]
    else:
        prefix = source
    queries = "\nPrint relation_preserve.\n"
    if with_extra:
        queries += "\nPrint relation_preserve_with_extra.\n"
    return prefix + queries


def coqc_report(workdir: Path) -> dict:
    workdir.mkdir(parents=True, exist_ok=True)
    main_v = workdir / "section_contract_main.v"
    other_v = workdir / "section_contract_other.v"
    shutil.copy(MAIN, main_v)
    shutil.copy(OTHER, other_v)

    checks = {}
    returncode, output = run_coqc([main_v])
    checks["compile_main"] = returncode == 0
    main_compile_output = output
    returncode, output = run_coqc([other_v])
    checks["compile_other"] = returncode == 0

    source = MAIN.read_text(encoding="utf-8")
    expected = {
        "open": (OPEN_BINDERS, OPEN_USED),
        "inner_closed": (INNER_CLOSED_BINDERS, INNER_CLOSED_USED),
        "full": (FULL_BINDERS, []),
    }
    states = {}
    for state, (expected_binders, expected_used) in expected.items():
        probe = workdir / f"state_{state}.v"
        probe.write_text(
            state_probe(source, state, with_extra=(state == "full")),
            encoding="utf-8",
        )
        returncode, output = run_coqc([probe])
        binders = [name for name, _ in parse_lambda_binders(output, "relation_preserve")]
        used = parse_used_section_variables(output)
        states[state] = {
            "coqc_exit_code": returncode,
            "binders": binders,
            "used_section_variables": used,
            "binders_ok": binders == expected_binders,
            "used_variables_ok": used == expected_used,
        }

    _, full_output = run_coqc([workdir / "state_full.v"])
    extra_binders = [
        name
        for name, _ in parse_lambda_binders(
            full_output, "relation_preserve_with_extra"
        )
    ]
    extra_ok = extra_binders == EXTRA_FULL_BINDERS

    positive = workdir / "positive_original_contract.v"
    negative = workdir / "negative_extra_contract.v"
    positive.write_text(POSITIVE_DOWNSTREAM, encoding="utf-8")
    negative.write_text(NEGATIVE_DOWNSTREAM, encoding="utf-8")
    positive_rc, positive_output = run_coqc(
        ["-R", workdir, "", positive]
    )
    negative_rc, negative_output = run_coqc(
        ["-R", workdir, "", negative]
    )
    positive_ok = positive_rc == 0
    negative_ok = (
        negative_rc != 0
        and "Prop" in negative_output
        and "expected to have type" in negative_output
    )

    other_probe = workdir / "other_probe.v"
    other_source = OTHER.read_text(encoding="utf-8")
    other_probe.write_text(
        other_source + "\nPrint IndependentRelationContract.relation_preserve.\n",
        encoding="utf-8",
    )
    _, other_output = run_coqc([other_probe])
    module_binders = [
        name
        for name, _ in parse_lambda_binders(
            other_output, "IndependentRelationContract.relation_preserve"
        )
    ]
    module_ok = module_binders == MODULE_BINDERS

    ok = (
        all(checks.values())
        and all(
            state["binders_ok"] and state["used_variables_ok"]
            for state in states.values()
        )
        and extra_ok
        and positive_ok
        and negative_ok
        and module_ok
    )
    return {
        "backend": "coqc",
        "ok": ok,
        "workdir": str(workdir),
        "checks": checks,
        "states": states,
        "extra_binders": extra_binders,
        "extra_contract_ok": extra_ok,
        "downstream": {
            "positive_first_lemma_compiles": positive_ok,
            "positive_output_tail": positive_output[-400:],
            "negative_extra_lemma_rejected": negative_ok,
            "negative_message_excerpt": " ".join(negative_output.split())[-500:],
        },
        "independent_module_binders": module_binders,
        "independent_module_ok": module_ok,
        "main_compile_output_tail": main_compile_output[-400:],
    }


def lsp_report() -> dict:
    from coqpyt.coq.proof_file import ProofFile

    report = {"backend": "lsp"}
    with ProofFile(str(MAIN), timeout=120) as proof_file:
        inspector = SectionContractInspector(proof_file)
        comparison = inspector.compare_closure(
            ["relation_preserve", "relation_preserve_with_extra"],
            "InnerRelation",
        )
        primary, extra = comparison
        report["before_close_names"] = primary.before_close.callable_names
        report["before_close_pending"] = [
            argument.name
            for argument in primary.before_close.pending_section_arguments
        ]
        report["closed_names"] = primary.closed.callable_names
        report["closed_pending"] = [
            argument.name
            for argument in primary.closed.pending_section_arguments
        ]
        report["replayed_names"] = primary.replayed.callable_names
        delta = compare_contracts(primary.closed, extra.closed)
        report["delta_added_arguments"] = delta.added_arguments

        proof_file.run()
        final_contract = proof_file.section_contract("relation_preserve")
        extra_final = proof_file.section_contract("relation_preserve_with_extra")
        report["final_names"] = final_contract.callable_names
        report["external_contract_compatible"] = check_contract_arguments(
            final_contract, EXTERNAL_CONDITIONS, aliases=ALIASES
        ).compatible
        extra_check = check_contract_arguments(
            extra_final, EXTERNAL_CONDITIONS, aliases=ALIASES
        )
        report["extra_missing_arguments"] = extra_check.missing_arguments
        report["bookkeeping"] = inspector.bookkeeping()
        report["closure_comparison"] = [item.to_dict() for item in comparison]
        report["final_contract"] = final_contract.to_dict()

    with ProofFile(str(OTHER), timeout=120) as other_file:
        other_file.run()
        other_contract = other_file.section_contract("relation_preserve")
        report["independent_module"] = other_contract.to_dict()

    report["ok"] = (
        report["before_close_names"] == OPEN_BINDERS
        and report["closed_names"] == INNER_CLOSED_BINDERS
        and report["replayed_names"] == INNER_CLOSED_BINDERS
        and report["delta_added_arguments"] == ["inner_extra_fact"]
        and report["final_names"] == FULL_BINDERS
        and report["external_contract_compatible"]
        and report["extra_missing_arguments"] == ["inner_extra_fact"]
        and report["independent_module"]["callable_names"] == MODULE_BINDERS
    )
    return report


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--backend",
        choices=["auto", "lsp", "coqc"],
        default="auto",
        help="verification backend (default: lsp when coq-lsp is available)",
    )
    parser.add_argument(
        "--workdir",
        default=None,
        help="scratch directory for the coqc backend (default: a temp directory)",
    )
    args = parser.parse_args(argv)

    backend = args.backend
    if backend == "auto":
        backend = (
            "lsp"
            if shutil.which("coq-lsp") is not None and shutil.which("coqtop") is not None
            else "coqc"
        )

    if backend == "coqc":
        workdir = Path(args.workdir) if args.workdir else Path(
            tempfile.mkdtemp(prefix="section_contract_coqc_")
        )
        report = coqc_report(workdir)
    else:
        report = lsp_report()

    print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
    if report.get("ok"):
        print(MARKER)
        return 0
    print("SECTION_CONTRACT_ACCEPTANCE_FAILED", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
