# Tracing Sharded Array Reads

This example traces the object reads made by the public `Array.__getitem__`
path for a sharded Zarr array. It records every object key, byte request,
resolved byte interval, and returned byte string at the Store boundary.

The array has two shards. Each shard contains four inner chunks:

```text
shape  = (2, 8)
chunks = (1, 2)     # 8 inner chunks total
shards = (2, 4)     # 4 inner chunks per shard, two shards
fill   = 0
```

Only the first inner chunk of the first shard is written:

```python
array[0:1, 0:2] = [[7, 8]]
```

Every other coordinate remains at the fill value. The write happens through
the ordinary synchronous API on a plain `MemoryStore` before the recording
wrapper is installed. The example does not change codecs, `write_empty_chunks`,
the write path, or any read tuning.

## Running

From the repository root, using the checkout's Python environment:

```bash
python examples/sharding_read_trace/sharding_read_trace.py
```

On Windows:

```powershell
.venv\Scripts\python.exe examples\sharding_read_trace\sharding_read_trace.py
```

The script runs the same experiment with `index_location="start"` and
`index_location="end"`, asserts the returned arrays, and prints the complete
trace.

## Measured layout

The default codecs in this checkout produce a single shard object with:

| Region | Bytes |
| --- | ---: |
| shard index | 68 |
| encoded inner-chunk payload | 17 |
| total stored object | 85 |

Only `c/0/0` exists. The second shard key `c/0/1` was never written.

| `index_location` | Index interval | Payload interval | Index request |
| --- | --- | --- | --- |
| `start` | `[0, 68)` | `[68, 85)` | `RangeByteRequest(0, 68)` |
| `end` | `[17, 85)` | `[0, 17)` | `SuffixByteRequest(68)` |

The index direction changes. The payload always occupies the other side of
the object. In both runs the same 17 encoded bytes
`28b52ffd20084100000700000008000000` were fetched and decoded to `[[7, 8]]`.

## Observed traces

Abbreviated from the script output:

| Read | Returned | Physical reads | Requests actually issued |
| --- | --- | ---: | --- |
| `a[0:1, 0:2]`, existing inner chunk | `[[7, 8]]` | 2 | index hit, then payload hit |
| `a[0:1, 2:4]`, empty inner chunk in a materialized shard | `[[0, 0]]` | 1 | index hit only |
| `a[:, 4:8]`, whole unwritten shard | 2 x 4 zeros | 1 | whole-object probe, key missing |
| `a[0:1, 4:6]`, one inner chunk in an unwritten shard | `[[0, 0]]` | 1 | index probe, key missing |
| `a[0:1, 1:6]`, crosses inner-chunk and shard boundaries | `[[8, 0, 0, 0, 0]]` | 3 | index hit, index miss, payload hit |

With `index_location="start"`, the five cases requested:

```text
existing:        c/0/0 range[0,68)   -> 68 B
                 c/0/0 range[68,85)  -> 17 B
empty inner:     c/0/0 range[0,68)   -> 68 B
whole shard:     c/0/1 whole object  -> missing
absent chunk:    c/0/1 range[0,68)   -> missing
cross boundary:  c/0/0 range[0,68)   -> 68 B
                 c/0/1 range[0,68)   -> missing
                 c/0/0 range[68,85)  -> 17 B
```

With `index_location="end"`, the index requests become suffix requests:

```text
existing:        c/0/0 suffix(-68)   -> 68 B at [17,85)
                 c/0/0 range[0,17)   -> 17 B
empty inner:     c/0/0 suffix(-68)   -> 68 B at [17,85)
whole shard:     c/0/1 whole object  -> missing
absent chunk:    c/0/1 suffix(-68)   -> missing
cross boundary:  c/0/0 suffix(-68)   -> 68 B at [17,85)
                 c/0/1 suffix(-68)   -> missing
                 c/0/0 range[0,17)   -> 17 B
```

The two runs return identical values. What moved is the location and direction
of the index request and, consequently, the physical location of the payload.

Which requests actually found bytes:

| Case | Index bytes | Payload bytes | Returned values come from |
| --- | --- | --- | --- |
| existing inner chunk | yes | yes | decoded payload |
| empty inner chunk in existing shard | yes | no | fill after the index marks the chunk absent |
| whole unwritten shard | no; key probe misses | no | fill after the whole-object probe returns `None` |
| one chunk in an unwritten shard | no; index probe misses | no | fill after the index loader returns `None` |
| cross-boundary slice | yes for `c/0/0`, no for `c/0/1` | yes for `c/0/0` only | payload plus fill |

## Materialized shard vs. absent shard

For an inner chunk that is absent inside a materialized shard, the shard object
exists, so the index fetch succeeds. The index entry for that local chunk is
`(MAX_UINT_64, MAX_UINT_64)`, `get_chunk_slice` returns `None`, and
`_pair_chunks_with_byte_ranges` drops the coordinate. The resulting range list
is empty, so no payload request is made and the decode/scatter path fills the
output.

For a whole shard that was never written, there are two distinct cases:

- A selection covering the whole shard takes the `_is_total_shard` branch and
  asks for the whole object. The key is absent, so the request returns `None`
  and no index bytes are available.
- A selection covering only one inner chunk of that shard takes the partial
  path and asks for the index range (or suffix). That probe also misses, again
  producing fill without a payload request.

Both cases look identical in the returned array. The first issues a whole
object request; the second issues an index-range or suffix request. Neither
reads payload bytes because there are none.

## Same result, different access

These two selections return the same two fill values:

```python
a[0:1, 2:4]  # -> [[0, 0]]
a[0:1, 4:6]  # -> [[0, 0]]
```

They are not equivalent at the storage layer:

- `a[0:1, 2:4]` reads `c/0/0`. The object exists, the index bytes are valid,
  and the index says the requested local inner chunk is absent. There is no
  payload request.
- `a[0:1, 4:6]` reads `c/0/1`. The object does not exist. The index probe
  returns no bytes at all.

The larger `a[:, 4:8]` case also returns fill values, but takes the whole-shard
path and issues one whole-object request for `c/0/1`, not an index-range
request. All three synthesize fill values through the same decode/scatter
path, so the returned elements do not reveal which storage states produced
them.

## Why returned element counts do not determine object reads

The measurements already show no fixed relationship:

| Returned elements | Physical reads |
| ---: | ---: |
| 2 | 2 (`a[0:1, 0:2]`) |
| 2 | 1 (`a[0:1, 2:4]` and `a[0:1, 4:6]`) |
| 8 | 1 (`a[:, 4:8]`) |
| 5 | 3 (`a[0:1, 1:6]`) |

Coalescing makes the relationship weaker still. For a partial shard read,
`_load_partial_shard_maybe` first reads the shard index and turns the present,
requested inner chunks into byte ranges. It passes those ranges to
`Store.get_ranges` (`src/zarr/codecs/sharding.py:1738`). That method plans
merged reads with `coalesce_ranges`, and `_fetch_group` issues one
`RangeByteRequest` spanning the whole group before slicing the result back into
the original input indices (`src/zarr/core/_coalesce.py:38-57`).

Therefore one physical `get` can serve several requested inner chunks, and a
range can include bytes for only one requested chunk or span gaps between
several. The number of returned elements is determined by the array selection;
the number of physical object reads is determined by shard existence, index
contents, inner-chunk placement, shard totality, and the coalescing plan. In
this deliberately sparse two-shard array only one payload range exists, so no
merge fires; the example still demonstrates that equal element counts come
from different object-access sequences.

## Source path

- `Array.__getitem__` enters the public read path
  (`src/zarr/core/array.py:2590`), which reaches `_get_selection`
  (`src/zarr/core/array.py:5629`) and submits chunk reads to the codec
  pipeline (`src/zarr/core/array.py:5716`).
- `ShardingCodec._decode_partial_single` decides between a whole-shard read
  and a partial read (`src/zarr/codecs/sharding.py:1085`). The sync counterpart
  is at `src/zarr/codecs/sharding.py:1288`; both use `_is_total_shard`
  (`src/zarr/codecs/sharding.py:1524`).
- `_shard_index_byte_range` maps `start` to
  `RangeByteRequest(0, index_size)` and `end` to
  `SuffixByteRequest(index_size)` (`src/zarr/codecs/sharding.py:1672`).
- `_load_shard_index_maybe` returns `None` when the shard key is missing
  (`src/zarr/codecs/sharding.py:1703`), which is why an unwritten shard yields
  fill without a payload request.
- `_pair_chunks_with_byte_ranges` omits coordinates whose index entry is
  absent (`src/zarr/codecs/sharding.py:1686`); an empty range list returns
  `{}` and issues no data request.
- `_ShardIndex.get_chunk_slice` returns `None` for an index entry of
  `MAX_UINT_64` (`src/zarr/codecs/sharding.py:253`).
- `decode_and_scatter_chunk` treats missing bytes as fill and scatters them
  into the output (`src/zarr/core/chunk_utils.py:193`).
- `Store.get_ranges` and `get_ranges_sync` define the coalescing entry points
  (`src/zarr/abc/store.py:414` and `src/zarr/abc/store.py:474`); the merged
  fetch and slicing logic is in `src/zarr/core/_coalesce.py:38`.

In short: a successful index read locates the index bytes, not the data bytes.
The index must then resolve a local inner chunk to a payload interval before a
data request can be issued. A missing shard, an index entry marked absent, and
an existing payload with stored zeros all look the same in the returned array,
but only the last case reads payload bytes.
