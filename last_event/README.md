# Segmented last-event confirmation

This package implements the shared semantics for a batch whose accepted events
are delivered as one segment or many ordered segments (for example, a main
record followed by empty or non-empty tail reports).

The central invariant is explicit presence:

- no accepted event in any segment means `LastEvent.status == EventPresence.EMPTY`
  and the public view is `{"received": false, "last": null}`;
- a valid payload `0`, `False`, `""`, or even `None` is still present, so the
  public view keeps `received: true` and the actual value;
- an empty segment only advances the segment counter. It never clears the last
  value or the segment that produced it;
- trailing empty segments therefore keep pointing at the last non-empty
  segment, including when that segment's final payload is zero.

## Python usage

```python
from last_event import resolve_main_and_tail, resolve_segments

result = resolve_main_and_tail([1, 2], [0])
assert result.value == 0
assert result.segment_index == 1
assert result.public_view() == {
    "received": True,
    "last": 0,
    "source_segment": {"index": 1, "segment_id": "tail"},
}

result = resolve_segments([[1, 2], [0], [], []])
assert result.value == 0
assert result.segment_index == 1
```

For interleaved batch reads and segment replays, use `LastEventService` or
`LastEventSession`. Batch ids and replay ids own separate cursors and cached
confirmations. Reading a confirmed result does not consume the session, so the
same session can continue processing other batches.

Each round fixes one optional payload type. Different rounds may use `int`,
`str`, or other types; `LastEventTracker(payload_type=int)` rejects values that
do not match that round.

The tracker keeps only the winning payload, its source segment/local index,
counters, and a fixed-size SHA-256 confirmation digest. It does not retain the
complete processed payload list.

## Lean evidence

`formal/LastEvent.lean` defines the same ordered fold and proves:

- folding arbitrary segments equals taking the last value of their flattening;
- regrouping the same accepted events into one segment preserves the last value;
- zero in a segment followed by empty segments remains `some 0`;
- the reported source index matches the last non-empty segment;
- fully empty rounds remain `Presence.empty`.

The optional `last_event.lean_bridge` can locate Lean 4, type-check the module,
and render/verify a concrete scalar replay claim with `decide`.
