# Zarr Capacity Diagnostic

This example measures what happens to physical storage when an existing,
non-sharded array is reopened with a different `write_empty_chunks` setting.
It is aimed at deployments that previously wrote all-fill chunks and now want
to skip them.

The script uses a local `LocalStore` and only public APIs:

- `zarr.create_array`, `zarr.open_array`, array reads/writes
- `Array.config`, `Array.nchunks_initialized`
- `Store.list` and `Store.getsize`

Storage snapshots are strictly read-only. The script never writes a sentinel or
otherwise mutates the array to measure it.

## Scenario

The array is `shape=(6,)`, `chunks=(2,)`, `dtype=int32`, `fill_value=0`, and
uncompressed. It starts under `write_empty_chunks=True` with:

- chunk 0: `[0, 0]` (all fill)
- chunk 1: `[7, 0]`
- chunk 2: `[7, 0]` (same value as chunk 1)

The same store is then reopened with `write_empty_chunks=False`. One write,
`array[2:6] = 0`, zeroes chunks 1 and 2, while chunk 0 is deliberately left
untouched. A second write, `array[0:2] = 0`, explicitly updates the old
all-zero control key.

Two separate fixtures repeat the data operations with a single configuration
throughout (`write_empty_chunks=True` and `write_empty_chunks=False`) so the
switched array can be compared against both policies.

## What to look for

- Reopening changes `array.config.write_empty_chunks`, but the four physical
  objects are unchanged. Existing all-fill keys are not removed retroactively.
- `config_source` records the public call that supplied the runtime setting.
  `write_empty_chunks` is not stored in the array metadata (`zarr.json`).
- Writing chunks 1 and 2 removes their keys because the chunk normalizer sees
  all-fill values. Chunk 0 remains until it is explicitly written, so it
  continues to count toward `nchunks_initialized` and stored bytes.
- The switch converges to the always-off fixture only after the control chunk
  is rewritten.
- Logical reads are identical in every case because a missing chunk reads as
  the fill value. Storage policy affects occupancy, not the effective array.

## Observed storage

The values below are from an uncompressed Zarr v3 array on this checkout. The
metadata object is 499 bytes for the `int32` fixture; data bytes count only
chunk keys.

| scenario | phase | config | data keys | data bytes | total bytes | initialized chunks |
| --- | --- | --- | --- | ---: | ---: | ---: |
| switch | initial | `True` | `c/0 c/1 c/2` | 24 | 523 | 3 |
| switch | reopened | `False` | `c/0 c/1 c/2` | 24 | 523 | 3 |
| switch | zero tail | `False` | `c/0` | 8 | 507 | 1 |
| switch | zero control | `False` | none | 0 | 499 | 0 |
| always on | zero control | `True` | `c/0 c/1 c/2` | 24 | 523 | 3 |
| always off | initial | `False` | `c/1 c/2` | 16 | 515 | 2 |
| always off | zero control | `False` | none | 0 | 499 | 0 |

The reopened row is byte-for-byte unchanged. After the tail write, the switched
array is not yet equivalent to the always-off fixture: `c/0` is an old
all-fill key retained by the previous policy. The explicit control write
removes it, and only then do the physical keys and counts converge.

## Running

```bash
uv run zarr_capacity_diagnostic.py
```

To keep the raw evidence for review:

```bash
uv run zarr_capacity_diagnostic.py --json-out capacity-report.json
```

## NaN caveat

The report also builds a small array with `fill_value=np.nan`. A normal
elementwise comparison says an all-NaN chunk is not equal to the fill value,
because `NaN != NaN`. Zarr correctly elides that chunk: the empty-chunk policy
must use NaN-aware all-equality, and it only runs that comparison when
`write_empty_chunks=False`. With `write_empty_chunks=True`, the write path
stores the chunk without consulting fill-value equality at all.
