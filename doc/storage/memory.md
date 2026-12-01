---
title: Memory
---

The Memory storage stores uploaded files in memory, which is suitable for
testing.

```rb
Shrine.storages[:store] = Shrine::Storage::Memory.new
```

By default, each storage instance uses a new Hash object for storing files,
but you can pass your own:

```rb
my_store = Hash.new

Shrine.storages[:store] = Shrine::Storage::Memory.new(my_store)
```

## Prefix cleanup plans

For maintenance workflows that preview a prefix before approval, use
`#plan_prefix` and `#execute_plan`:

```rb
plan = storage.plan_prefix("run/")
storage.execute_plan(plan)
```

The plan freezes the exact ids and per-object generations shown in the
preview. Execution deletes only entries whose generation still matches;
overwritten or delete-and-rewritten objects are reported as skipped, and
objects added after the plan are never touched. See
[Prefix Cleanup Plans](../prefix_cleanup.md) for the full JSON and resumption
contract. `#delete` and `#delete_prefixed` retain their immediate deletion
semantics.
