# Stop-bound read-only evidence

`pygdbmi.stop_evidence` collects debugger reads as evidence that can always be
traced back to the concrete target halt during which each byte was observed.

## The problem

A benign measurement ELF exposes three independently readable quantities: an
acquisition sequence number, a clock and a sensor value.  Reads are separate
GDB/MI commands, and a naive table can splice the sequence number read at one
halt together with a sensor value read at a later halt.  Every individual
number is real, but the combined row is not a record of any single stop.

Two factors make the splice easy:

- A breakpoint can auto-stop again at the *same* address and symbol, so address
  or symbol identity cannot prove two reads belong to the same halt.
- A read can still be outstanding when the target resumes.  GDB may even flush
  the buffered read result before the `*running` notification that invalidated
  it, so arrival order alone is not a safe attribution rule.

## Attribution model

- Each `*stopped` notification opens a stop with a unique, never-reused
  `stop_id` (`stop-0001`, `stop-0002`, ...).
- The coordinator owns the MI token counter.  A read token is reserved while a
  specific stop is active, so every result knows which stop issued it.
- Records drained in one pump are treated as a batch.  If the batch contains a
  `*running` or a new `*stopped`, outstanding reads of the stop being left are
  voided *before* any buffered results in the same batch settle.  A result
  therefore cannot be claimed by either the old or the new stop.
- A result with no owning in-flight read is retained as a *voided orphan* with
  its raw bytes and an explanatory error, never merged into a stop.
- Reads from different threads keep their own stop rows even when address and
  value coincide; equal bytes never imply one shared record.

## Partial and failed reads

Each field records byte ranges as half-open `[start, end)` intervals:

- `covered`: ranges actually received, with raw hex bytes;
- `missing`: ranges never observed;
- status `complete`, `partial`, `failed`, `voided` or `pending`.

A later halt never fills a missing interval of an earlier halt.  A field that
is only partially read stays partial and exposes both ranges explicitly.

## Bounded, non-blocking storage

- In-flight state is capped by `max_inflight`; reserving beyond it raises
  `OverflowError`, so memory use is bounded by the number of outstanding reads.
- Finalized stops are appended to an append-only JSONL journal and can be
  detached from live memory; the journal entry remains.
- Restarting a batch voids only that batch's pending reads.  Independent
  readers continue to settle, so a slow reader and a restarted batch do not
  block each other.

## Read-only guarantee

Every evidence command must match an explicit allow-list of inspection
commands.  Memory writes, register writes, breakpoint changes, assignment via
the debugger, or any non-allow-listed command raise `ReadOnlyViolation` before
reaching GDB.  The inferior's own sampling flow and guest memory are not
modified by evidence collection.  Session control (`-exec-run`,
`-exec-continue`) is kept separate from the read path used for captured values.

## Re-opening history

The JSONL journal stores one JSON object per line with a schema version and a
SHA-256 digest of the field bytes.  Re-saving a stop appends a new revision;
loading keeps the latest revision per `stop_id`, so a re-opened history still
reports each stop as `complete`, `voided` or `unfinished`.

## Independent verification

`build_report(stops)` emits one row per real stop.  Each field row carries the
attributing `stop_id`, thread and frame, the covered/missing intervals, the raw
hex bytes and a stop-level digest.  A reviewer can independently re-open the
same ELF in GDB, halt at the same symbol and confirm that the bytes match while
the attribution stays tied to the observed stop rather than to an address.

## Layout

- `models.py` - statuses, fragments, fields and stop data model with interval
  arithmetic and JSON round-tripping.
- `coordinator.py` - I/O-free state machine: tokens, stop identity, batch
  lifecycle transitions and voiding.
- `journal.py` - append-only, re-openable JSONL persistence and digests.
- `session.py` - read-only GDB adapter, pumping loop and bounded in-flight set.
- `report.py` - per-stop rows with attribution, intervals and raw bytes.
- `tests/measurement_app/measure.c` - benign ELF with three globals and a
  stable landmark symbol hit repeatedly at the same address.
