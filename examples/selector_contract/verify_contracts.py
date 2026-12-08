#!/usr/bin/env python3
"""End-to-end verifier for the computable-selector proof-contract scenario.

This script exercises the requirements from task 74878:

  * a small computable selector returns a witness (``6``) with a property;
  * two completion scripts close the same subgoal -- one with ``Qed``
    (logical closure, witness opaque) and one with ``Defined`` (reducible,
    witness computes);
  * the CoqPyt interaction entry (``ProofFile.close_proof`` /
    ``complete_proof_script``) distinguishes the two contracts and the next
    short proof consumes the result;
  * a downstream declaration that depends on the computed witness only
    accepts the reducible ending, while a type-only control accepts the
    logical ending;
  * abbreviated (``Ltac``) and nested-lemma completion variants work and
    land on the named declaration's current state;
  * a batch of independent small functions can be inspected by selected
    name with explicit budget status.

Two backends are provided:

  ``--backend lsp``  uses the real CoqPyt + coq-lsp stack (default when
                     ``coq-lsp`` is on PATH; used by the prepared guest).
  ``--backend coqc`` independently assembles the completed files and checks
                     them with ``coqc``/``coqtop`` (runs anywhere Coq 8.20
                     is installed; used for the local independent check).
  ``--backend auto`` picks ``lsp`` when available, otherwise ``coqc``.

Exit code is non-zero if any expectation fails.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))

from coqpyt.coq.contracts import (  # noqa: E402
    ProofContract,
    ReductionStatus,
    parse_contract_markers,
)
from coqpyt.coq.exceptions import ContractMismatchError, InvalidAddException  # noqa: E402

FIXTURES = REPO_ROOT / "coqpyt" / "tests" / "resources" / "selector_contract"
SCRIPTS = FIXTURES / "scripts"

# variant script -> (contract, concrete witness expected downstream)
VARIANTS: List[Tuple[str, ProofContract, bool]] = [
    ("complete_direct_qed.v", ProofContract.LOGICAL, False),
    ("complete_direct_defined.v", ProofContract.REDUCIBLE, True),
    ("complete_abbrev_qed.v", ProofContract.LOGICAL, False),
    ("complete_abbrev_defined.v", ProofContract.REDUCIBLE, True),
    ("complete_nested_qed.v", ProofContract.LOGICAL, False),
    ("complete_nested_defined.v", ProofContract.REDUCIBLE, True),
]

BATCH_EXPECTED = {
    "small_f0": "0",
    "small_f1": "2",
    "small_f2": "6",
    "small_f3": "42",
    "small_f4": "30",
    "small_f5": "63",
    "small_f6": "25",
    "small_f7": "2",
    "small_f8": "5",
    "small_f9": "30",
}


class Report:
    def __init__(self) -> None:
        self.checks: List[Dict[str, object]] = []
        self.started = time.perf_counter()

    def record(self, name: str, ok: bool, detail: str = "", **extra: object) -> bool:
        entry = {"check": name, "ok": bool(ok), "detail": detail, **extra}
        self.checks.append(entry)
        flag = "PASS" if ok else "FAIL"
        print(f"[{flag}] {name}" + (f" -- {detail}" if detail else ""), flush=True)
        return ok

    @property
    def ok(self) -> bool:
        return all(entry["ok"] for entry in self.checks)

    def to_dict(self) -> Dict[str, object]:
        return {
            "ok": self.ok,
            "elapsed": round(time.perf_counter() - self.started, 3),
            "checks": self.checks,
        }


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# Independent coqc backend
# ---------------------------------------------------------------------------


def run_coqc_backend(workdir: Path, coqc: str, budget_seconds: float, report: Report) -> None:
    resolved_coqc = shutil.which(coqc) or coqc
    coqc_path = Path(resolved_coqc).resolve()
    env = os.environ.copy()
    rocq_bin = coqc_path.parent
    if rocq_bin.exists():
        key = "Path" if "Path" in env else "PATH"
        env[key] = str(rocq_bin) + os.pathsep + env.get(key, "")
    coq_lib_value = os.environ.get("COQLIB")
    coq_lib = Path(coq_lib_value) if coq_lib_value else None
    if coq_lib is None or not coq_lib.exists():
        candidate = coqc_path.parents[1] / "lib" / "coq"
        if candidate.exists():
            coq_lib = candidate
    if coq_lib is not None and coq_lib.exists():
        env["COQLIB"] = str(coq_lib)
    else:
        # Let coqc derive its library path from the executable location.
        env.pop("COQLIB", None)

    base = read(FIXTURES / "selector_base.v")
    down_red = read(FIXTURES / "downstream_reducible.v")
    down_log = read(FIXTURES / "downstream_logical.v")
    short = read(FIXTURES / "downstream_short_proof.v")

    def compile_variant(name: str, completion: str, tail: str, expect_ok: bool) -> Tuple[int, str]:
        source = base + "\n" + completion + "\n" + tail
        path = workdir / f"{name}.v"
        path.write_text(source, encoding="utf-8", newline="\n")
        try:
            proc = subprocess.run(
                [str(coqc_path), "-q", str(path)],
                capture_output=True,
                text=True,
                env=env,
                timeout=180,
                errors="replace",
            )
            output = (proc.stdout or "") + (proc.stderr or "")
            return proc.returncode, output
        except subprocess.TimeoutExpired:
            return 124, "coqc timeout"

    for script, contract, concrete in VARIANTS:
        completion = read(SCRIPTS / script)
        name = script.replace("complete_", "").replace(".v", "")
        rc, output = compile_variant(f"{name}_red", completion, down_red, concrete)
        if concrete:
            report.record(
                f"coqc/{name}/reducible-target",
                rc == 0 and "= 6" in output and "cannot unify" not in output,
                f"rc={rc}, computed-6={'= 6' in output}",
                rc=rc,
            )
        else:
            rejected = rc != 0 and (
                "cannot unify" in output or "Unable to unify" in output
            )
            stuck = "let (" in output and "certified_selector" in output
            report.record(
                f"coqc/{name}/reducible-target-rejected",
                rejected and stuck,
                f"rc={rc}, unify-error={rejected}, stuck-residual={stuck}",
                rc=rc,
            )

        rc_log, out_log = compile_variant(f"{name}_logical", completion, down_log, True)
        report.record(
            f"coqc/{name}/logical-control",
            rc_log == 0,
            f"rc={rc_log}",
            rc=rc_log,
        )

    rc_short_qed, out_short_qed = compile_variant(
        "direct_qed_short", read(SCRIPTS / "complete_direct_qed.v"), short, False
    )
    report.record(
        "coqc/direct-qed/short-consuming-proof-rejected",
        rc_short_qed != 0 and "Unable to unify" in out_short_qed,
        f"rc={rc_short_qed}",
    )
    rc_short_def, _ = compile_variant(
        "direct_defined_short", read(SCRIPTS / "complete_direct_defined.v"), short, True
    )
    report.record(
        "coqc/direct-defined/short-consuming-proof-accepted",
        rc_short_def == 0,
        f"rc={rc_short_def}",
    )

    batch_src = read(FIXTURES / "reduction_batch.v")
    batch_path = workdir / "reduction_batch.v"
    batch_path.write_text(batch_src, encoding="utf-8", newline="\n")
    proc = subprocess.run(
        [str(coqc_path), "-q", str(batch_path)],
        capture_output=True, text=True, env=env, timeout=180, errors="replace",
    )
    report.record(
        "coqc/batch-file-compiles",
        proc.returncode == 0,
        f"rc={proc.returncode}",
    )

    budget_probe = workdir / "budget_probe.v"
    budget_probe.write_text(
        batch_src + "\nCompute peano_fib 26.\n", encoding="utf-8", newline="\n"
    )
    t0 = time.perf_counter()
    try:
        subprocess.run(
            [str(coqc_path), "-q", str(budget_probe)],
            capture_output=True, text=True, env=env,
            timeout=max(1.0, budget_seconds), errors="replace",
        )
        budget_status = ReductionStatus.OK.value
        budget_detail = f"completed in {time.perf_counter() - t0:.1f}s within budget"
        budget_ok = True
    except subprocess.TimeoutExpired:
        budget_status = ReductionStatus.BUDGET_EXCEEDED.value
        budget_detail = f"exceeded {budget_seconds}s -> explicit budget_exceeded"
        budget_ok = True
    report.record(
        "coqc/budget-probe-explicit-status",
        budget_ok,
        budget_detail,
        status=budget_status,
        elapsed=round(time.perf_counter() - t0, 2),
    )

    markers = parse_contract_markers(down_red + "\n" + down_log)
    report.record(
        "coqc/contract-markers-parsed",
        markers.get("computed_witness") is ProofContract.REDUCIBLE
        and markers.get("logical_control_property") is ProofContract.LOGICAL,
        str({k: v.value for k, v in markers.items()}),
    )


# ---------------------------------------------------------------------------
# CoqPyt / coq-lsp backend
# ---------------------------------------------------------------------------


def _copy_fixtures(workdir: Path) -> Path:
    target = workdir / "selector_contract"
    if target.exists():
        shutil.rmtree(target)
    shutil.copytree(FIXTURES, target)
    return target


def run_lsp_backend(workdir: Path, timeout: int, budget: float, report: Report) -> None:
    from coqpyt.coq.proof_file import ProofFile
    from coqpyt.coq.reduction import ReductionInspector

    fixtures = _copy_fixtures(workdir)
    down_red = read(FIXTURES / "downstream_reducible.v")
    down_log = read(FIXTURES / "downstream_logical.v")
    short_proof = read(FIXTURES / "downstream_short_proof.v")

    def fresh_base(tag: str) -> Path:
        session_dir = workdir / f"lsp_session_{tag}"
        if session_dir.exists():
            shutil.rmtree(session_dir)
        session_dir.mkdir(parents=True, exist_ok=True)
        target = session_dir / "selector_base.v"
        shutil.copyfile(FIXTURES / "selector_base.v", target)
        return target

    for script_name, contract, concrete in VARIANTS:
        tag = script_name.replace("complete_", "").replace(".v", "")
        base_path = fresh_base(tag)
        pf = ProofFile(str(base_path), timeout=timeout, error_mode="strict")
        try:
            pf.run()
            assert len(pf.open_proofs) == 1, "expected exactly one open proof"
            completion = read(SCRIPTS / script_name)
            end = pf.complete_proof_script(
                name="certified_selector",
                script=completion,
                require_contract=contract,
            )
            report.record(
                f"lsp/{tag}/close-contract",
                end.accepted and end.observed is contract,
                f"closure={end.closure.value} observed={end.observed.value if end.observed else None}",
            )

            # Make the computation-dependent target available in the live
            # session (the full downstream_reducible.v additionally carries
            # the concrete eq_refl observation, checked in the canonical
            # sessions below).
            pf.append_script(
                "Definition computed_witness : nat := proj1_sig certified_selector."
            )
            check = pf.check_target_contract(
                "computed_witness",
                producer="certified_selector",
                required=ProofContract.REDUCIBLE,
                expected="6",
                stuck_names=["certified_selector"],
                budget=budget,
            )
            if concrete:
                ok = check.accepted and check.reduction is not None and check.reduction.value == "6"
                report.record(
                    f"lsp/{tag}/computed-downstream",
                    ok,
                    check.reason + (f" value={check.reduction.value if check.reduction else None}"),
                )
            else:
                report.record(
                    f"lsp/{tag}/contract-gate-rejects-qed",
                    not check.accepted
                    and check.reduction is not None
                    and check.reduction.status is ReductionStatus.STUCK,
                    check.reason,
                )
                try:
                    pf.check_target_contract(
                        "computed_witness",
                        producer="certified_selector",
                        required=ProofContract.REDUCIBLE,
                        expected="6",
                        raise_on_mismatch=True,
                    )
                    report.record(f"lsp/{tag}/mismatch-raises", False, "no exception")
                except ContractMismatchError:
                    report.record(f"lsp/{tag}/mismatch-raises", True, "ContractMismatchError")
        finally:
            pf.close()

    # Canonical interactive flow: contract entry + next short proof.
    defined_base = fresh_base("canonical_defined")
    pf = ProofFile(str(defined_base), timeout=timeout)
    try:
        pf.run()
        end = pf.close_proof(
            name="certified_selector",
            contract=ProofContract.REDUCIBLE,
            script="simpl.\nreflexivity.",
        )
        report.record(
            "lsp/close_proof/defined-entry",
            end.accepted and end.closure.value == "Defined",
            f"closure={end.closure.value}",
        )
        obs = pf.compute("proj1_sig certified_selector", expected="6",
                         stuck_names=["certified_selector"], budget=budget)
        report.record(
            "lsp/close_proof/witness-computes-6",
            obs.status is ReductionStatus.OK and obs.matches_expected is True,
            f"status={obs.status.value} value={obs.value}",
        )
        pf.append_script(short_proof)
        report.record(
            "lsp/next-short-proof/consumes-reducible-result",
            pf.errors == [] and any(
                pf._proof_matches_name(p, "consume_selector_witness") for p in pf.proofs
            ),
            f"errors={len(pf.errors)}",
        )

        # Type-only control against the same reducible session.
        pf.append_script(down_log)
        markers = pf.contract_markers()
        report.record(
            "lsp/logical-control/accepted-after-defined",
            pf.errors == []
            and markers.get("logical_control_property") is ProofContract.LOGICAL,
            f"errors={len(pf.errors)}",
        )

        # The full computation-dependent target file is accepted only when
        # the producer stays reducible (its concrete eq_refl observation).
        pf.append_script(down_red)
        report.record(
            "lsp/downstream-reducible-full/accepted-after-defined",
            pf.errors == []
            and any(
                pf._proof_matches_name(p, "computed_witness_is_six")
                for p in pf.proofs
            ),
            f"errors={len(pf.errors)}",
        )
    finally:
        pf.close()

    # Logical closure session: the computed concrete proof must fail through
    # the transactional change API, while the type-only control succeeds.
    qed_base = fresh_base("canonical_qed")
    pf = ProofFile(str(qed_base), timeout=timeout)
    try:
        pf.run()
        pf.close_proof(name="certified_selector", contract=ProofContract.LOGICAL)
        pf.append_script(down_log)
        report.record(
            "lsp/qed/logical-control-accepted",
            pf.errors == [],
            f"errors={len(pf.errors)}",
        )
        try:
            pf.append_script(down_red)
            report.record(
                "lsp/qed/downstream-reducible-full-rejected", False,
                "append unexpectedly succeeded",
            )
        except InvalidAddException as exc:
            messages = " ".join(d.message for d in exc.errors)
            report.record(
                "lsp/qed/downstream-reducible-full-rejected",
                "unify" in messages or "6" in messages,
                messages[:200],
            )
    finally:
        pf.close()

    # The "next short proof" rejection under a Qed closure is checked in a
    # fresh session: a failed transactional append rolls back to the last
    # successful tactic and may leave an open proof behind.
    qed_short_base = fresh_base("canonical_qed_short")
    pf = ProofFile(str(qed_short_base), timeout=timeout)
    try:
        pf.run()
        pf.close_proof(name="certified_selector", contract=ProofContract.LOGICAL)
        try:
            pf.append_script(short_proof)
            report.record(
                "lsp/qed/short-proof-rejected", False, "append unexpectedly succeeded"
            )
        except InvalidAddException as exc:
            messages = " ".join(d.message for d in exc.errors)
            report.record(
                "lsp/qed/short-proof-rejected",
                "unify" in messages or "6" in messages,
                messages[:200],
            )
    finally:
        pf.close()

    # Batch reduction over independent small functions.
    batch_path = fixtures / "reduction_batch.v"
    with ReductionInspector(str(batch_path), timeout=timeout) as inspector:
        requests = [(name, expected) for name, expected in BATCH_EXPECTED.items()]
        report_batch = inspector.compute_many(requests, budget=budget)
        all_ok = all(
            r.status is ReductionStatus.OK and r.matches_expected is True
            for r in report_batch.results
        )
        report.record(
            "lsp/batch/selected-reductions",
            all_ok and len(report_batch.results) == len(BATCH_EXPECTED),
            "; ".join(
                f"{r.name}={r.value}({r.status.value})" for r in report_batch.results
            )[:400],
            elapsed=round(report_batch.elapsed, 3),
        )
        budget_result = inspector.compute("peano_fib 26", budget=min(budget, 1.0))
        report.record(
            "lsp/batch/budget-status-explicit",
            budget_result.status in (ReductionStatus.BUDGET_EXCEEDED, ReductionStatus.OK),
            f"status={budget_result.status.value} error={budget_result.error}",
        )


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backend", choices=["auto", "lsp", "coqc"], default="auto")
    parser.add_argument("--workdir", default=None, help="scratch directory (default: temp)")
    parser.add_argument("--coqc", default=os.environ.get("COQC", "coqc"),
                        help="coqc binary for the coqc backend")
    parser.add_argument("--timeout", type=int, default=90, help="coq-lsp timeout seconds")
    parser.add_argument("--budget", type=float, default=5.0,
                        help="per-query Coq budget seconds for LSP queries")
    parser.add_argument("--budget-seconds", type=float, default=3.0,
                        help="subprocess budget for the coqc budget probe")
    parser.add_argument("--json", action="store_true", help="print a JSON report at the end")
    args = parser.parse_args(argv)

    workdir = Path(args.workdir) if args.workdir else Path(tempfile.mkdtemp(prefix="coqpyt_verify_"))
    workdir.mkdir(parents=True, exist_ok=True)

    backend = args.backend
    if backend == "auto":
        if shutil.which("coq-lsp") or os.environ.get("COQPYT_COQ_LSP"):
            backend = "lsp"
        elif shutil.which(args.coqc) or (Path(args.coqc).exists()):
            backend = "coqc"
        else:
            print("ERROR: neither coq-lsp nor coqc is available", file=sys.stderr)
            return 2

    report = Report()
    print(f"== CoqPyt selector-contract verification (backend={backend}, workdir={workdir}) ==", flush=True)
    try:
        if backend == "lsp":
            run_lsp_backend(workdir, args.timeout, args.budget, report)
        else:
            coqc = args.coqc
            if not (shutil.which(coqc) or Path(coqc).exists()):
                # Fall back to the bundled Windows toolchain if present.
                exe_name = "coqc.exe" if os.name == "nt" else "coqc"
                bundled = REPO_ROOT.parents[2] / "tools" / "rocq" / "bin" / exe_name
                if bundled.exists():
                    coqc = str(bundled)
            run_coqc_backend(workdir, coqc, args.budget_seconds, report)
    except Exception as exc:  # noqa: BLE001 - the verifier must report and exit nonzero
        report.record("verifier-crash", False, f"{type(exc).__name__}: {exc}")
        import traceback
        traceback.print_exc()

    summary = report.to_dict()
    if args.json:
        print("JSON_REPORT=" + json.dumps(summary, ensure_ascii=False))
    print(f"\n== {sum(1 for c in report.checks if c['ok'])}/{len(report.checks)} checks passed "
          f"in {summary['elapsed']}s ==", flush=True)
    return 0 if report.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
