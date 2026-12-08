# Coq Stepwatch

Per-sentence timing and diagnostics for short Coq exercises, aligned to the
real execution boundaries of `coqc`. It answers a question Alectryon's
whole-block timing cannot: which *single* proof step dominates, and how does
rewriting a helper lemma change that step.

## What it measures

- Real compile-phase timing per vernacular sentence via `coqc -time-file`,
  including wall, user and system seconds.
- A slow, non-proof initialization is timed as its own sentence and is never
  folded into the small lemma next to it.
- Four distinct step states:
  - `measured` — the command ran and has a real timing;
  - `waiting` — not sent to Coq yet (prefix stepping);
  - `failed` — the command raised a Coq error or a proof was never closed;
  - `missing` — never reached because an earlier step failed.
- Repeated short runs after a warm-up give median, min/max, IQR and a
  coefficient of variation, so measurement noise is visible.
- Before/after versions are aligned by declaration, with bare tactics
  disambiguated by their enclosing lemma.
- Stored goal/error text is hard-capped (`--goal-limit`), so reporting only
  selected steps keeps retained text constant even when goals expand hugely.
- Peak working-set memory is sampled in the background while each compile runs.

## Layout

- `coq_stepwatch/` — splitter, `coqc` backend, statistics, prefix stepping.
- `samples/slow_exercise/` — `before.v` / `after.v` (helper-lemma rewrite).
- `samples/unclosed/unclosed.v` — legal syntax, proof left open.
- `samples/prefix_lemmas/` — the completed `firstn_length_le` exercise plus
  three independent checks (empty list, overshoot, general universal use).
- `scripts/run_acceptance.py` — regenerates `reports/acceptance.{md,json}`.
- `tests/` — unit tests and real-`coqc` integration tests.

## Usage

Put Coq on `PATH`, then:

```powershell
# One compile, every sentence
python -m coq_stepwatch.cli once samples/slow_exercise/before.v

# Warm-up + repeated runs, two versions aligned by declaration
python -m coq_stepwatch.cli --warmup 1 --runs 4 compare `
  samples/slow_exercise/before.v samples/slow_exercise/after.v `
  --json reports/compare.json

# Prefix compile: sentences after index 5 stay "waiting"
python -m coq_stepwatch.cli step samples/slow_exercise/before.v --up-to 5

# Full acceptance evidence
python scripts/run_acceptance.py --runs 4 --warmup 1
```

## The prefix-length exercise

`firstn_length_le` keeps its original universal statement:

```coq
Lemma firstn_length_le :
  forall (A : Type) (n : nat) (l : list A), length (firstn n l) <= n.
```

It is proved by induction on `n`, destructing the list in the successor case.
The three check files compile independently with
`coqc -Q samples PrefixLab`:

- `check_empty.v` — empty list for arbitrary `n`;
- `check_overshoot.v` — requested length larger than the list;
- `check_general.v` — the universal statement at arbitrary type/length/list.

## Test

```powershell
python -m pytest tests -q
```

Tests that need Coq are skipped automatically when `coqc` is absent.
