# FinishedJobRegistry observation diagnostic

Run from the repository root:

```console
python -m diagnostics.finished_registry_observation
```

The module uses an in-memory fake Redis and a fake clock. It does not connect to
a real Redis server and does not modify RQ's behaviour.

The report rebuilds the same four-item fixture six times:

- read-only: `get_job_ids(cleanup=False)`
- default page: `get_job_ids()` (default `cleanup=True`)
- single member: `job_id in registry`
- each under a fixed clock and an advancing clock

Every scenario reports the read result, ordered sorted-set members, job-hash
existence before and after observation, and every observable write command on a
single timeline. A test-only `DEL` is fired after a read so the boundary item's
hash is visibly present before and absent after the query; the report labels it
as a fixture event rather than cleanup.

Useful options:

```console
python -m diagnostics.finished_registry_observation --format json
python -m diagnostics.finished_registry_observation --output report.md
python -m diagnostics.finished_registry_observation --no-repeat-check
```

By default the diagnostic runs the whole matrix twice and records a
determinism fingerprint in the report.
