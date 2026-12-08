# Tactic trace delivery for question 74875

This directory contains a self-contained Lean 4 trace-analysis delivery for a
short parity equivalence proof with rolled-back `first` branches, a paired
one-condition sample, macro-generated steps without independent positions, and
a trace-budget storm.

All Lean files use only the Lean core and compile independently with the
local Lean 4.33.1 toolchain:

```powershell
$lean = 'E:\GSB\lowlevel-formal-20261209\tools\lean\lean-4.33.1-windows\bin\lean.exe'
& $lean .\lean\Equivalence.lean
& $lean .\lean\TraceSamples.lean
& $lean .\lean\BudgetStorm.lean
```

The current verification artifacts in `reports/compile_report.json` and
`reports/SUMMARY.md` were produced by the end-to-end demo and report
`all_ok = true`.

## Run the verification

From the repository root with the workspace virtualenv:

```powershell
$env:PYTHONUTF8 = '1'
.\.venv\Scripts\python.exe -X utf8 .\tactic_trace_delivery\run_demo.py

.\.venv\Scripts\python.exe -m pytest -o addopts='' -p no:cacheprovider -q `
  tests\test_tactic_trace_delivery.py
```

The pytest module has offline tests over captured real REPL responses plus
live tests that independently compile every Lean sample and drive the local
LeanInteract REPL. Set `TACTIC_TRACE_SKIP_LIVE=1` to run only the offline
record-analysis tests.

## Lean samples

- `lean/Equivalence.lean` completes the missing reverse direction
  `isEven_reverse : n % 2 = 0 -> IsEven n`.
  - The failed `arm0` uses `refine ⟨?w, ?h⟩`, closes the witness goal with
    `exact n / 2`, then fails on a local `have parity_bridge` whose type is
    `n % 2 = 0` while the remaining goal is `n = 2 * (n / 2)`.
  - `first` rolls back that arm. `arm1` applies the real top-level
    `TacticTraceDelivery.parity_bridge n h` and closes the reverse proof.
  - `isEven_forward` and `isEven_iff_mod_two` are checked in the same file;
    separate `lean` processes confirm both directions.
- `lean/TraceSamples.lean` contains `sample_rollback` (`hcond : n % 2 = 1`)
  and `sample_first_success` (`hcond : n % 2 = 0`). Their outer `first`
  blocks are byte-identical; only the condition changes. The `close_mod_lt`
  macro emits two substantive nodes sharing a synthetic range.
- `lean/BudgetStorm.lean` generates 40 short failing `fail` arms and one
    winning `omega` arm in one `first` command.

## Python records and failed-attempt inspection

`tracekit.analyzer.analyze_batch` parses the real LeanInteract response
requested with `infotree="full"`, `allTactics=True`, and
`declarations=True`. Each `TraceReport.short_record()` is JSON-serializable
and separates committed steps, aborted observations, branch summaries,
same-name resolution, and budget omission markers.

In a live Python session:

```python
import json
from pathlib import Path

from tracekit.analyzer import analyze_batch, strip_hash_commands

delivery = Path("tactic_trace_delivery")
code = strip_hash_commands((delivery / "lean/Equivalence.lean").read_text(encoding="utf-8"))
raw = json.loads((delivery / "reports/raw/Equivalence.raw.json").read_text(encoding="utf-8"))
batch = analyze_batch(code, raw, sample_id="Equivalence", source_file="Equivalence.lean")
report = batch["isEven_reverse"]

short = report.short_record()
failed_view = report.get_failed_attempt("arm0")
print(short["committed_branch_id"], failed_view["branch"]["outcome"])
```

For a returned or saved short JSON record, use the viewer:

```python
import json
from tracekit.viewer import view_failed_attempt

record = json.loads(
    Path("tactic_trace_delivery/reports/Equivalence.isEven_reverse.short.json").read_text(encoding="utf-8")
)
view = view_failed_attempt(record, "arm0")
print(view["failure"]["message"])
```

The same workflow is available from the command line:

```powershell
.\.venv\Scripts\python.exe .\tactic_trace_delivery\show_failed_attempt.py `
  .\tactic_trace_delivery\reports\Equivalence.isEven_reverse.short.json --list

.\.venv\Scripts\python.exe .\tactic_trace_delivery\show_failed_attempt.py `
  .\tactic_trace_delivery\reports\Equivalence.isEven_reverse.short.json `
  --branch arm0 --text
```

## Tracing budget and goal-only entry

`TraceReport.short_record(trace_budget=12)` always retains the committed
branch and every branch summary. When detailed aborted steps exceed the
budget, excess observations are replaced by an explicit
`aborted_step_observations_budget` marker with omitted/retained counts. The
complete parsed trace remains in `reports/*.full.json` and the untouched REPL
response remains in `reports/raw/*.raw.json`.

The goal-only path is deliberately separate:
`LeanTraceRunner.goal_only` sends a plain `Command(cmd=code)` with no
`infotree`, `allTactics`, `declarations`, or `setOptions` fields. Turning
detailed tracing off therefore does not add analysis overhead or change the
original validity/goals entry point.

## Artifact map

- `tracekit/analyzer.py` - branch reconstruction, state effects, macro-safe
  observation merging, source-arm parsing, and same-name resolution.
- `tracekit/model.py` - serializable records, budget markers, and standalone
  Lean compilation helper.
- `tracekit/lean_runner.py` - LeanInteract goal-only and traced runners plus
  failed-arm replay.
- `tracekit/viewer.py` - inspect failed branches from short/full JSON records.
- `run_demo.py` - compiles samples, runs the REPL, writes reports, and checks
  every requirement.
- `fixtures/` - captured real REPL responses used by offline regression tests.
- `reports/` - current short/full records, raw responses, replays, compile
  report, goal-only result, and `SUMMARY.md`.
