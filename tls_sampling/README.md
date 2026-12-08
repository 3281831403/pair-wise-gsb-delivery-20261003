# tls_sampling

Per-thread thread-local storage (TLS) analysis from **ELF templates** and
**controlled runtime samples**.

## Why both an ELF template and samples?

The `PT_TLS` segment and `STT_TLS` symbols in an ELF file only describe the
*template*: the initial bytes copied when a thread first instantiates a
module's TLS block.  They cannot say what a thread sees after it has written
its own copy.  Runtime values are instead captured externally by a debugger
and stored in a JSON Lines sample log.  This package joins the two without
ever touching the observed process.

## The three instance states

| State     | Meaning                                                        |
|-----------|----------------------------------------------------------------|
| `absent`  | the thread has not yet instantiated the module's TLS block     |
| `present` | the block exists; its bytes were captured (may legitimately be 0) |
| `unknown` | the external snapshot carried no record for this (thread, module) |

`absent` and "present, value zero" are always reported separately, and an
incomplete snapshot never discards cells that *were* delivered.

## Sample log format (JSON Lines)

One JSON object per line, keyed by a `run_id` and (for runtime records) a
`stop_id`:

- `run` - session envelope (architecture, endianness)
- `image` - a loaded module with a `PT_TLS` segment and its on-disk path
- `stop` - a real debugger stop point
- `thread` - a thread existing at a stop, with register snapshot (`fs_base`)
- `tls_observation` - `present`/`absent` for a (thread, module) pair
- `tls_memory` - raw bytes (`value_hex`) of one variable, with its record `id`

Every reported runtime value keeps the originating `sample_id`, so each result
traces back to an exact line of the sampling round.

## Components

- `elf_template.py` - read-only `PT_TLS`/`STT_TLS` metadata via pyelftools.
- `samples.py` - streaming JSONL reader; records are filtered while scanning,
  so a query's working memory depends on the request, not the file size.
- `analyzer.py` - joins samples and templates into per-thread reports.
- `gdb_collector.py` - read-only GDB collector (plus `FakeGdbBackend` for
  tests).  It resolves TLS addresses with GDB's own machinery and reads
  inferior memory; it never evaluates expressions that could run inferior code.
- `cli.py` - command line front end.

## Usage

```sh
# Inspect the template (initial values) on its own, no process needed.
python -m tls_sampling.cli template test/tls_fixtures/build/libalpha.so

# Report per-thread runtime values at the latest (or a specific) stop.
python -m tls_sampling.cli query samples.jsonl --group-by-thread
python -m tls_sampling.cli query samples.jsonl \
    -v libalpha:shared_tls -t 1 -s ab-before
```

## Fixtures

`test/tls_fixtures` holds:

- `src/` - two shared libraries defining the same-named `shared_tls`, plus a
  pthread worker whose alpha/beta order is selected at runtime (`ab`/`ba`).
- `build_fixtures.py` - cross-compiles the ELF libraries (clang; `--no-worker`
  when no Linux libc/pthread is available).
- `collect_gdb.py` - runs the worker under GDB on a Linux target and emits the
  sample logs, stopping before and after each first TLS access.
- `make_golden_samples.py` - deterministic golden JSONL logs used by the unit
  tests, including the incomplete-snapshot and thread-reuse scenarios.

The lifecycle scenario records a first-accessing thread exiting and a fresh
worker reusing its thread id *before* first access: the new worker is reported
`absent` and never inherits the exited thread's value.
