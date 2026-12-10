# Dual-Channel Partition Evidence

The `lean_interact.dual_channel` module provides a context-isolated ledger for splitting one ordered input collection into two complementary channels. Each evaluation stores the current condition identity, both ordered sequences, count invariants, generated Lean checks, accepted declarations, and persisted evidence.

## Why context identity matters

Two conditions can have the same display name or even the same channel size while describing different predicates. Every partition context therefore has:

- a unique `context_id` and sequence number;
- a stable `predicate_id` derived from the decidable expression;
- a unique Lean namespace;
- a panel that shows the condition name, predicate id, expression, namespace, and current counts.

Switching the active context never reuses conclusions from another condition. Follow-up declarations generated through `add_accepted_reference` reference only theorem names from the selected context's namespace.

## Command-line workflow

Create a deterministic 200-sample session with two same-size but distinct predicates:

```bash
python -m lean_interact.dual_channel demo --output evidence --count 200
```

Inspect a persisted panel without starting Lean:

```bash
python -m lean_interact.dual_channel panel --evidence evidence
```

Open a fresh process and rerun every stored Lean source and follow-up declaration:

```bash
python -m lean_interact.dual_channel verify --evidence evidence
```

The evidence directory contains `session.json`, the generated Lean sources under `lean/`, `manifest.json`, and `verification-report.json` after verification. The built-in 200-sample example stays far below the 12 MiB evidence target and completes in a few seconds on a machine with the prebuilt Lean 4.33.1 REPL.

## Python API

```python
from lean_interact import DualChannelSession, LeanProofVerifier, PredicateSpec, verify_evidence

inputs = [position % 20 for position in range(200)]
session = DualChannelSession(name="partition-session")

with LeanProofVerifier(timeout=60) as verifier:
    first = session.evaluate(
        inputs,
        PredicateSpec(name="matched_size", kind="lt", value=10),
        verifier=verifier,
    )
    second = session.evaluate(
        inputs,
        PredicateSpec(name="matched_size", kind="ge", value=10),
        verifier=verifier,
    )

    session.add_accepted_reference(
        first.context_id,
        declaration_name="same_named_condition_claim",
        verifier=verifier,
    )
    session.add_accepted_reference(
        second.context_id,
        declaration_name="same_named_condition_claim",
        verifier=verifier,
    )

bundle = session.save("dual-channel-evidence")
report = verify_evidence(bundle.path)
print(report.passed, report.verified_count, bundle.total_bytes)
```

A custom callable can be partitioned in pure Python even when no decidable Lean expression is available:

```python
from lean_interact import PartitionCondition

condition = PartitionCondition(
    name="custom-rule",
    predicate=lambda value: isinstance(value, str) and value.islower(),
)
context = session.evaluate(["abc", "A1", "def"], condition)
assert context.claim_status == "not_formable"
```

`not_formable` means that no universal Lean declaration could be formed because the condition lacks a decidable premise. It is separate from an empty channel, which is a verified data result such as `left.count == 0` for `always_false`.

## Failure isolation

Each context is recorded independently. If a Lean query fails, `LeanProofVerifier` returns a failed `ProofRecord` instead of raising through the ledger; the Python channel readings and all earlier accepted contexts remain in `session.contexts`. `verify_evidence` continues through the remaining contexts and writes a per-context report.

For offline tests or deterministic ledger checks, pass `RecordingProofVerifier(clean=True)` to `evaluate` and `verify_evidence`.

## Custom REPL location

`LeanProofVerifier()` automatically uses `LEAN_INTERACT_REPL_PATH` and `LEAN_INTERACT_LAKE_PATH`, or the `compiled_lean_interact_repl` and `lake_executable` fields in a checkout-level `.gsb-environment.json`. For a standard LeanInteract setup, pass an explicit configuration:

```python
from lean_interact import LeanREPLConfig, LeanProofVerifier

config = LeanREPLConfig(local_repl_path="/path/to/repl", build_repl=False, lake_path="/path/to/lake")
verifier = LeanProofVerifier(config=config)
```
