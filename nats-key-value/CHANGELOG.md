# Unreleased

- Rework `KeyValue.purge_deletes` into a revision-bounded cleaner. It snapshots
  the stream head, purges each expired marker with an exclusive sequence bound,
  retains markers below the age threshold, protects concurrently resurrected
  keys, and defers keys whose boundary cannot be proven. Returns a
  `CleanupReport` covering purged, retained, resurrected and deferred keys.
- Add `TombstoneCleaner`, `TombstoneStore`, `TombstoneMarker`,
  `BoundaryRecord`, `CleanupReport`, `CleanupItem`, `CleanupOutcome` and
  `Resurrection` for scripting/testing the cleanup boundary.

# 0.1.0

Initial release
