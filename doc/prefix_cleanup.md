# Prefix Cleanup Plans

The `Memory` and `FileSystem` storages expose the same two-phase cleanup
contract for maintenance tooling:

1. **Preview / plan** - `storage.plan_prefix(prefix)` snapshots the objects
   currently under a prefix into an immutable `Shrine::Storage::PrefixCleanup::Plan`.
2. **Approve & execute** - the maintenance side shows the plan to an
   approver and later calls `storage.execute_plan(plan)`, which deletes
   exactly the batch that was previewed.

The approver's batch and the objects actually deleted are the same set.
Execution never re-lists the prefix, so objects created after the preview
(for example `run/new` while the approval is pending) are never swept.

## Generation guards

Every object carries a backend-managed **generation** token. A generation is
assigned on every upload and the registry entry is removed on delete. The
plan records the generation it observed; at execution time an entry is
deleted only when the current generation still matches.

This detects both kinds of drift that can happen while waiting for approval:

- the same id is overwritten with different content;
- the object is deleted and then rewritten with byte-identical content.

The guard deliberately does **not** rely on content length, content hash
equality, or file mtimes: an identical rewrite is still a new generation and
is reported as skipped. Content size and SHA-256 are recorded in the plan as
inspection evidence only.

For `Memory` the generation registry lives in the storage instance. For
`FileSystem` it is persisted in a `.shrine-prefix-cleanup.json` sidecar at
the storage root (excluded from object listings), so generations survive a
new storage instance on the same directory.

## Prefix boundaries

Prefixes use segment-boundary matching with forward slashes: `"run/"` (or
`"run"`) matches `run/a` and the exact id `run`, but never `runs/c`,
`runx/d`, or `run-1/e`. Backslashes are normalized to `/` on Windows.

## Usage

```ruby
require "shrine/storage/memory"

storage = Shrine::Storage::Memory.new
storage.upload(StringIO.new("a"), "run/a")
storage.upload(StringIO.new("b"), "run/b")
storage.upload(StringIO.new("c"), "runs/c")

# Preview for the approver; the plan is JSON-serializable.
plan = storage.plan_prefix("run/")
puts plan.to_json
# => {"token":"...","prefix":"run","count":2,
#     "entries":[{"id":"run/a","generation":1,"size":1,"digest":"..."},
#                {"id":"run/b","generation":2,"size":1,"digest":"..."}]}

# While approval is pending the uploader changes objects...
storage.upload(StringIO.new("different"), "run/a")   # new generation
storage.delete("run/b")
storage.upload(StringIO.new("b"), "run/b")           # identical bytes, new generation
storage.upload(StringIO.new("new"), "run/new")       # not part of the plan

result = storage.execute_plan(plan)
result.counts
# => {:total=>2, :deleted=>0, :already_deleted=>0, :skipped=>2, :pending=>0}
result.skipped_ids # => ["run/a", "run/b"]

storage.exists?("run/new") # => true
storage.exists?("runs/c")  # => true
```

The same code works unchanged with `Shrine::Storage::FileSystem.new(dir)`
(and with the `prefix:` option).

## Execution results and resumption

Each `Outcome` has one of four statuses:

- `:deleted` - generation matched and the object was deleted in this run;
- `:already_deleted` - the entry is already gone (for example removed by an
  earlier interrupted run of the same plan); counted as processed;
- `:skipped` - the object still exists but its generation changed
  (`reason: :generation_changed`);
- `:pending` - not attempted because execution stopped at `limit:`.

`Result` provides `deleted_ids`, `already_deleted_ids`, `skipped_ids`,
`pending_ids`, `processed_ids`, `counts`, `complete?`, and JSON
serialization via `to_h`/`to_json`.

A plan can be executed repeatedly and safely resumed after an interruption:

```ruby
# Graceful partial run: delete at most one object, leave the rest pending.
partial = storage.execute_plan(plan, limit: 1)
partial.interrupted # => true
partial.pending_ids # => the entries not attempted yet

# Crash simulation: raise from the per-outcome callback after a deletion.
begin
  storage.execute_plan(plan_d) do |outcome, entry|
    raise "interrupted" if entry.id == "run/d" && outcome.deleted?
  end
rescue RuntimeError
  # The deletion of run/d is durable.
end

# Continue with the exact same plan.
resumed = storage.execute_plan(plan_d)
resumed.already_deleted_ids # => ["run/d"]
```

The legacy `Storage#delete(id)` and `Storage#delete_prefixed(prefix)` entry
points keep their original semantics and continue to work; the plan API is an
additional, safer maintenance contract.

## Verification

- `test/storage/prefix_cleanup_plan_test.rb` - shared Minitest contract suite
  run against both backends (23 tests).
- `test/storage/prefix_cleanup_scenario.rb` - executable end-to-end narrative
  from the task on both backends, printing plan/result JSON reports and
  asserting the final object sets:

  ```sh
  ruby -Ilib test/storage/prefix_cleanup_scenario.rb
  ```

  It exits non-zero on any failed assertion and prints `ALL_SCENARIOS_PASSED`
  on success.
