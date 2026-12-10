# Concatenated Records Course

This directory contains a dependency-safe Lean 4 solution for concatenating
sample records while keeping actual positions and declared lengths in the same
parameter scope. It uses only the Lean standard library and was checked with
Lean `4.33.1`.

## Files

- `ConcatenatedRecords.lean`: public record, concatenation, segment
  localization, distinguishable read results, exact-record receipts, and
  regression examples.
- `Benchmark.lean`: executable check for 200 short records, 1,200 position
  checks, 200 candidate checks, empty-segment cases, and equal junction
  values.
- `verify_repl.py`: runs the course through two independent local Lean REPL
  sessions using the installed `lean_interact` package.

## Key design

`Sample α` stores `values`, `length`, and `length_ok : values.length = length`.
`Segment α n` is the dependent boundary
`{ record : Sample α // record.length = n }`; therefore every downstream index
uses the same `n`. `Segment.append` produces `Segment α (n + m)` and carries
the list-length proof through the concatenation.

`locate` assigns a valid global position to `Location.inLeft` or
`Location.inRight` using only the boundary `n`. `readConcat` returns either a
`foundLeft`/`foundRight` result with a legal `Fin` index and value, or an
`outOfBounds` result with the failed bound evidence. The compact `classify`
view exposes the same three outcomes to local reports.

`Receipt α n input` pins the exact confirmed `Sample` in its type parameter.
Another record with the same length but different values cannot replace that
receipt at a usage point. `checkCandidate` is total and returns `Except`; a
rejected candidate does not mutate or invalidate earlier receipts.

## Verification

Type-check the public module:

```powershell
lean course/ConcatenatedRecords.lean
```

Run the REPL acceptance script:

```powershell
.\.venv\Scripts\python.exe course\verify_repl.py
```

The script reports public declarations, per-session timing, the rejected
boundary candidate, recovery after that local failure, and the course directory
size. In the supplied environment it passed with 200 records and a course
directory far below 16 MiB.

Run the standalone 200-record benchmark after placing a compiled olean on
`LEAN_PATH`:

```powershell
$tmp = Join-Path $env:GSB_MXC_SHELL_TMP 'course-records'
New-Item -ItemType Directory -Force $tmp | Out-Null
lean course/ConcatenatedRecords.lean -o "$tmp/ConcatenatedRecords.olean" -i "$tmp/ConcatenatedRecords.ilean"
$env:LEAN_PATH = $tmp
Push-Location course
lean --run Benchmark.lean
Pop-Location
```
