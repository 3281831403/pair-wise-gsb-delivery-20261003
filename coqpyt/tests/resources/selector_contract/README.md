# Selector contract fixtures (task 74878)

A small *computable selector* with a certified witness, used to exercise the
CoqPyt interaction entry that distinguishes **logical closure** (`Qed`,
opaque) from **reducibility-preserving closure** (`Defined`, transparent).

## Files

- `selector_base.v` — the selector `next_multiple 4 10` (computes the
  witness `6`), the property `WitnessGood`, the `Ltac close_selector_goal`
  abbreviation, the nested helper lemma `selector_goal_aux`, and the named
  open declaration `certified_selector` with one remaining subgoal.
- `scripts/complete_{direct,abbrev,nested}_{qed,defined}.v` — the six
  completion scripts: direct tactics, the `Ltac` abbreviation, and the
  nested-lemma application, each ending with `Qed` or `Defined`.
- `downstream_reducible.v` — the computation-dependent target. Its marker
  `(* @coqpyt-contract: reducible *)` sits above `Definition computed_witness`
  (`proj1_sig certified_selector`); `Lemma computed_witness_is_six`
  observes the concrete value `6` by reduction. It is accepted only when the
  producer ends with `Defined`; under `Qed` the projection stays stuck and
  `reflexivity` fails to unify the residual with `6`.
- `downstream_logical.v` — the type-only control marked
  `(* @coqpyt-contract: logical *)`. It uses `proj2_sig` and works for both
  endings because it only relies on the sigma type.
- `downstream_short_proof.v` — the "next short proof" consuming the closed
  result (`proj1_sig certified_selector = 6`).
- `reduction_batch.v` — ten independent small functions plus several large
  proof bodies and a Peano-fib budget probe, for the targeted batch
  reduction inspector.

## Checks

- Automated tests (real coq-lsp; skipped when `coq-lsp` is absent):
  `coqpyt/tests/test_selector_contract.py`.
- Standalone verifier with a CoqPyt/LSP backend and an independent `coqc`
  backend:

  ```bash
  python examples/selector_contract/verify_contracts.py --backend coqc \
      --coqc /path/to/coqc.exe
  python examples/selector_contract/verify_contracts.py --backend lsp
  ```

The `coqc` backend assembles `selector_base.v` with each completion script
and downstream snippet in a scratch directory and reproduces both
downstream behaviors independently of CoqPyt.

## Python API

```python
from coqpyt.coq.proof_file import ProofFile
from coqpyt.coq.contracts import ProofContract
from coqpyt.coq.reduction import ReductionInspector

with ProofFile("selector_base.v", timeout=90) as pf:
    pf.run()
    # Choose the ending contract for the named declaration.
    result = pf.close_proof(
        name="certified_selector",
        contract=ProofContract.REDUCIBLE,   # or ProofContract.LOGICAL (Qed)
        script="simpl.\nreflexivity.",
    )
    assert result.accepted
    # Append the next short proof / downstream declarations normally.
    pf.append_script(open("downstream_reducible.v", encoding="utf-8").read())
    # Target contract gate: marker + producer ending + reduction observation.
    check = pf.check_target_contract(
        "computed_witness", producer="certified_selector",
        required=ProofContract.REDUCIBLE, expected="6",
    )

# Batch inspection of selected independent functions.
with ReductionInspector("reduction_batch.v") as inspector:
    report = inspector.compute_many([("small_f3", "42"), "small_f7"])
```

Budget exhaustion is returned as
`ReductionStatus.BUDGET_EXCEEDED` (never raised as a bare timeout); the
batch probe session is reset so later selected declarations still work.
