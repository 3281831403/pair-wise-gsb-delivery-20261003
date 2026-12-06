# Unreleased

- Add `KeyValue.get_as_of` for read-only, point-in-time batch reads bounded by a
  shared stream revision. Distinguishes `VALUE`, `DELETED`, `PURGED`, `ABSENT`,
  and `UNKNOWN` outcomes, reports the visible `HistoryRange`, and never lets
  records stored after the bound fill a missing key. Repeated keys are answered
  independently. `kv.get(key, revision=...)` single-message lookups are
  unchanged.
- Add `nats.key_value.testing.InMemoryMessageSource`, a sequence-controlled
  local stand-in for deterministic as-of tests without a NATS server.

# 0.1.0

Initial release
