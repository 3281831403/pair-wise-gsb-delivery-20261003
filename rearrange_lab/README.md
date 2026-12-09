# Rearrangement Lab

A multiplicity-aware checker for the lecture's pure rearrangement step, built
on the checked-out [PyPantograph](../README.md) REPL and Lean 4.33.1.

The bug being checked: comparing only the **value set** is enough for
pairwise-distinct samples but fails once duplicates occur. The concrete
regression is `[2, 5]` vs `[2, 5, 5]` — same value set `{2, 5}`, different
multiplicity of `5` (`1` vs `2`), so the lists are **not** position
rearrangements. The corrected criterion is equality of per-value counts,
which Lean's `List.perm_iff_count` identifies with `List.Perm`.

## Commands

All commands use the project virtualenv / Python on `PATH`.

```sh
# Canonical local batch: exactly 200 duplicate-bearing groups,
# one Pantograph REPL session, outputs normal + rejected classes.
python run_rearrange_batch.py

# New-session consumer: independently check arbitrary targets for every
# accepted relation persisted in the registry (fresh Pantograph session).
python run_rearrange_consumer.py --targets 2,5,7,99

# Value-set-only diagnosis (default witness is the 2/5 duplicate case).
python run_rearrange_setonly.py --a 2,5 --b 2,5,5

# Heavy, non-timed whole-artifact kernel verification:
# fresh `lean` compiles of the guarantee + generated batch file and a
# Pantograph frontend.process compile (2924 units, 0 errors).
python -m rearrange_lab.cli deep-check

# Just the fresh-process Lean compile checks.
python -m rearrange_lab.cli lean-check

# Rebuild rearrange_output/evidence.zip from the current artifacts.
python -m rearrange_lab.cli rearchive

# Contract tests (8 tests, ~14 s).
python -m pytest tests -q
```

Useful batch flags: `--size N`, `--seed`, `--inject-fail G0002` (fault
isolation hook), `--verify-point-goals` (slower live Pantograph goals for
every probe point), `--frontend-check`, `--lean-check`, `--output DIR`.

## Layout

- `lean/RearrangeGuarantee.lean` — the published general guarantee:
  `SameValueSet`, `SameMultiplicity`, `rearrangement_iff_multiplicity`
  (wraps `List.perm_iff_count`), count/membership preservation, absent-target
  zero-count lemma, finite-union bridge, and the concrete `2`/`5` cross-checks.
- `rearrange_lab/dataset.py` — deterministic 200-group dataset (8 curated
  `2`/`5` and name-collision cases + 192 generated groups; 100 accepted and
  100 rejected).
- `rearrange_lab/oracle.py` — independent Python `Counter` oracle and the
  value-set-only diagnosis (`incomplete` vs sound `rejected`).
- `rearrange_lab/lean_source.py` — renders `GeneratedBatch.lean`: one
  namespace `RearrangeLabGenerated.Group_XXXX` per input group, `left`/`right`
  definitions, per-point `count_left_v`/`count_right_v` theorems, a short
  `sample_points_consumer` declaration applying those theorems, the
  `arrangement`/`not_arrangement` decision, an `arbitrary_target_contract` for
  accepted groups, and a `generic_guarantee_instance` per group.
- `rearrange_lab/lean_bridge.py` — Pantograph `Server` wrapper
  (`goal.start` + `goal.tactic("decide")` + `goal.root`) and fresh-process
  `lean` compilation with toolchain discovery.
- `rearrange_lab/batch.py` — orchestration, per-instance isolation, stage
  timing, JSONL progress, summary and report.
- `rearrange_lab/registry.py` — atomic `verified_relations.json` ledger.
- `rearrange_lab/consumer.py` — new-session arbitrary-target consumer.
- `rearrange_lab/archive.py` — `evidence.zip` builder enforcing the 16 MiB cap.
- `tests/test_rearrange_lab.py` — contract, Lean compile, live Pantograph,
  timing/archive, and fault-recovery/subprocess new-session tests.

## Outputs (`rearrange_output/`)

- `batch_summary.json` — counts, per-stage timings, 12 s verdict, archive stats.
- `batch_results.jsonl` — one event per group as it is verified (crash-resilient).
- `verified_relations.json` — stable registry consumed by new sessions.
- `GeneratedBatch.lean` / `RearrangeGuarantee.lean` — kernel-checked sources.
- `set_only_diagnostics.json` — 53 set-only queries (52 `incomplete`, 1 sound
  `rejected` for differing sets).
- `deep_verification.json` — fresh-`lean` + Pantograph frontend results.
- `consumer_checks.json` — 400/400 arbitrary-target checks (100 accepted ×
  targets `2,5,7,99`).
- `evidence.zip` — all evidence (~70 KiB, limit 16 MiB).
- `fault_demo/` — injected-failure run: G0002 cannot complete, the other 23
  relations are verified and 33/33 consumer checks pass in a new session.

## Timing on the assigned machine (Lean 4.33.1, Windows)

- Canonical 200-group batch: `total_s ≈ 3.6 s` inside the process
  (≈ 4.7 s wall including interpreter/PowerShell startup), well under 12 s.
- Deep whole-artifact verification: ≈ 19–24 s (separate, non-timed lane).
- Consumer 400 checks in a fresh REPL session: ≈ 6.5 s wall.
- Evidence archive: ≈ 72 KiB of the 16 MiB limit.
