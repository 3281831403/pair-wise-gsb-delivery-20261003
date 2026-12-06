# NATS Key-Value

A Python client for the NATS Key-Value store, built on JetStream.

## Features

- Create, update, and delete buckets
- Put, get, create, update, delete, and purge keys
- Optimistic concurrency via revisions
- Per-key history
- Per-key TTL
- Watch for changes with key pattern filters
- List keys and bucket statuses
- Point-in-time ("as of revision") batch reads with a shared upper bound

## Installation

```bash
pip install nats-key-value
```

Requires Python 3.13+ and a NATS server with JetStream enabled.

## Usage

```python
import asyncio
from nats.client import connect
from nats.jetstream import new as new_jetstream
from nats.key_value import KeyValueConfig, create_or_update_key_value

async def main():
    client = await connect("nats://localhost:4222")
    js = new_jetstream(client)

    kv = await create_or_update_key_value(js, KeyValueConfig(bucket="config"))

    await kv.put("greeting", b"Hello World!")

    entry = await kv.get("greeting")
    print(f"{entry.key} = {entry.value.decode()} (revision {entry.revision})")

    await kv.delete("greeting")

    await client.close()

if __name__ == "__main__":
    asyncio.run(main())
```

## Point-in-time reads (`get_as_of`)

`get` returns the *current* value of a key. `get_as_of` instead answers which
single stored record covered a batch of keys **as of a fixed stream revision**.
All keys share one read-only scan bounded by the same revision, so the answers
form one consistent view even while the live stream keeps receiving later
messages. Records stored after the bound can never fill in a missing key.

```python
result = await kv.get_as_of(["A", "B", "C"], revision=12)

# The stream window observed during the read.
print(result.range.first_sequence, result.range.last_sequence, result.range.bound)

for r in result.results:
    # r.status is one of VALUE, DELETED, PURGED, ABSENT, UNKNOWN.
    print(r.key, r.status, r.covering_revision, r.note)
    if r.entry is not None:
        print(r.entry.value)
```

The statuses keep hard-to-distinguish cases separate:

- `VALUE` — a `PUT` record covered the key; `entry` holds it.
- `DELETED` / `PURGED` — a tombstone covered the key; `covering_revision`
  identifies that tombstone.
- `ABSENT` — no record exists at or before the bound, and the full history from
  sequence 1 is visible, so the key genuinely never appeared.
- `UNKNOWN` — no record exists at or before the bound, but older records were
  cleaned (or the bound precedes the visible range), so absence cannot be
  proven. `range.truncated` indicates cleaned history.

Pass `AsOfQuery` objects for per-key bounds (repeating a key yields a separate
result), or omit the revision to bound the read at the latest retained
sequence. The existing single-message lookup, `kv.get(key, revision=N)`, is
unchanged.

For deterministic, server-free tests, inject an in-process message source:

```python
from nats.key_value import AsOfQuery
from nats.key_value.testing import InMemoryMessageSource, StoredMessage

source = InMemoryMessageSource([...], first_sequence=1)
result = await kv.get_as_of([AsOfQuery("A", 12)], source=source)
```

## License

MIT

## Contributing

Contributions welcome. Submit a Pull Request on GitHub.
