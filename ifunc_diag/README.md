# ifunc_diag — local IFUNC implementation diagnostics

`ifunc_diag` answers a question the static symbol report cannot: when the same
benign test ELF runs under two QEMU instances with different CPU features and
exposes a single public (GNU indirect, `STT_GNU_IFUNC`) entry name, **which
concrete implementation actually executed in each run** — or whether the data
is insufficient to tell.

It is pure Python on top of the in-tree
[pyelftools](https://github.com/eliben/pyelftools), plus a self-contained GDB
collector. Nothing requires a live network at analysis time.

## The three possible answers

For every watched symbol, each run record ends in exactly one state:

| Status | Meaning |
| --- | --- |
| `not_resolved` | At the first call the indirect GOT/PLT slot still pointed at the lazy resolver trampoline; no implementation had been selected yet. |
| `resolved` | The debugger observed the indirect call bind and the implementation entry it reached. |
| `insufficient_trace` | The symbol was never reached (or no breakpoint sample was captured), so the question cannot be answered from this run. This is a sampling limitation, not a fact about the binary. |

## Evidence is always labelled

Reports tag every line so a maintainer can tell how strongly it is supported:

- `[ELF]` — read from the ELF file only (symbol type, bind, resolver vaddr,
  GOT/PLT relocation, build-id, SONAME). Reproducible offline from file bytes.
- `[TRACE]` — observed by the debugger during one specific process run
  (trampoline, post-call target, real stop address, instruction bytes).
- `[INFER]` — this tool's conclusion from combining static and trace facts.

The static report only proves the *declaration* (one public IFUNC name). It can
never, by itself, say which implementation a CPU selected.

## Three addresses with three distinct meanings

The prompt requires these never to be conflated, so each is a separate field:

- `trampoline_vaddr` — address executed **before** the first call (PLT stub /
  lazy resolver entry).
- `post_call_vaddr` — address reached **after** the indirect jump resolves
  (the selected implementation's entry).
- `stop_vaddr` — where the debugger **actually stopped** (its PC at the event).

Collapsing any two would make a PLT address look like a chosen implementation.
An ordinary, non-IFUNC imported symbol (e.g. `puts`) is recorded with the same
structure in every run as a control.

## Run isolation and module unload

- A record belongs to exactly one process address space. A numeric address is
  **never** borrowed from another run, even when the value is identical. The
  comparison uses image-relative positions, not runtime virtual addresses, so
  ASLR slides between runs do not cause false matches.
- When a module is unloaded its mapping is retired. Resolving an address in it
  afterwards returns an explicit `UNLOADED` result instead of back-filling from
  a stale mapping or another run. The symbol is then reported as
  `insufficient_trace` with an explanatory note.

## Comparing two runs

Two CPU feature sets may select different implementations that happen to
return the same value. The verdict therefore keys on **where execution entered
the implementation**: the image-relative offset plus the first instruction
bytes. The return value is printed as secondary evidence and never decides the
verdict.

- same `(SONAME, image offset)` and same instruction bytes →
  `same_implementation`
- different image-relative entry, or differing bytes at the same offset →
  `different_implementation`
- either run did not resolve → `unconfirmed`

## Batch auditing without resident process images

Each run is persisted as a small JSON record. The `batch` command loads one
record, audits it, and releases it before opening the next. At most one record
is bound at a time; there is no aggregate in-memory corpus of process images.

## Command line

```sh
# 1. Collect a trace in run A (local executable).
python -m ifunc_diag.cli collect \
  --run-id qemu-baseline --cpu-label baseline \
  --target ./demo_ifunc \
  --symbol memcpy --ifunc-symbol memcpy \
  --symbol puts \
  --trace-out run-a.jsonl

# 2. Collect run B (different CPU features). For a QEMU system-mode guest,
#    start it with "-s" (gdbserver on :1234) and attach instead:
#      --remote localhost:1234
python -m ifunc_diag.cli collect \
  --run-id qemu-avx --cpu-label avx512 \
  --target ./demo_ifunc \
  --symbol memcpy --ifunc-symbol memcpy \
  --symbol puts --gdb gdb \
  --trace-out run-b.jsonl

# 3. Classify each trace into a compact record (with static ELF evidence).
python -m ifunc_diag.cli analyze run-a.jsonl --record-out run-a.json
python -m ifunc_diag.cli analyze run-b.jsonl --record-out run-b.json

# 4. Compare the two records.
python -m ifunc_diag.cli compare run-a.json run-b.json --json-out verdict.json

# Audit many records independently, one at a time.
python -m ifunc_diag.cli batch --strict run-a.json run-b.json
```

## No-guest quick demo and tests

The full decision pipeline can be exercised without QEMU or a guest OS:

```sh
python scripts/ifunc_diag_demo.py
python -m unittest test.test_ifunc_diag -v
```

The demo fabricates two JSONL traces whose return values match but whose
implementation entries differ, then runs the real ingestion, comparison and
reporting code. Tests build synthetic ELF objects (including `STT_GNU_IFUNC`,
an undefined imported control symbol and relocations) entirely in Python, so
they run even where an ELF linker is unavailable.

## Package layout

- `model.py` — frozen data containers and the three-state `ResolveStatus`.
- `elfstatic.py` — static-only ELF reader (the declaration half).
- `addressbook.py` — per-run address→image mapping; unload and isolation rules.
- `gdb_backend.py` — the GDB Python collector and its local/remote driver.
- `ingest.py` — JSONL trace parsing and status classification.
- `compare.py` — image-relative, instruction-aware two-run comparison.
- `report.py` — tagged `[ELF]`/`[TRACE]`/`[INFER]` text reports.
- `cli.py` — `collect`, `analyze`, `compare`, `batch` subcommands.
