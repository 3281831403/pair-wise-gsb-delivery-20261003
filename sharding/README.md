# RSpec shard planning (archiveable + replayable)

A small, self-contained tool that turns RSpec's timing history into a shard
plan you can archive as a JSON file, then replay from a separate process. It
builds on the local `rspec-core` checkout without modifying RSpec itself.

## Why top-level groups are the atomic unit

The planner never splits an example group. The examples inside a top-level
group share a single context lifecycle (`before(:context)` /
`after(:context)` run once for the whole group). Pulling two examples of one
group onto different shards would tear that lifecycle apart and could not make
the balancing any more correct, so each top-level group — with all of its
descendants — is assigned to exactly one shard.

## The two phases

### Producer: `generate`

Loads the spec files through RSpec's own `ConfigurationOptions`, so the
candidate set is the exact one produced by the runner's enabled **files,
line numbers and tags**. It then weighs every surviving top-level group from
the timing file and balances the groups with a deterministic
Longest-Processing-Time (LPT) greedy pass:

1. sort groups by descending estimated weight, breaking ties by the group's
   public id;
2. place each group on the currently lightest shard.

Because ordering is decided by weight + id rather than load order, the
partition is independent of the order spec files happen to be loaded in.

### Consumer: `replay`

Runs in a fresh process. It reloads the candidates under the runner's current
filters, compares them to the archived plan, and **refuses to run on drift**
with a concrete report. Only when the candidates match does it restrict the
already-filtered world to the chosen shard's groups and run them. It never
re-plans and never hands a missing group's work to another shard.

Shard selection prunes `RSpec.world.example_groups` rather than passing group
ids as positional CLI targets. A positional id is a file-scoped inclusion that
RSpec's filter manager deliberately lets take precedence over tag filters, so
using it would bypass the user's tags; pruning the group list after the normal
filters have run preserves every tag/line constraint.

## Plan stability on the demo suite

The demo suite is:

| group | examples | measured total |
| ----- | -------- | -------------- |
| A     | 2        | 5s + 5s = 10s  |
| B     | 1        | 6s             |
| C     | 1        | 4s             |

### Plan 1 — full timing, two shards

LPT sorts `A(10)`, `B(6)`, `C(4)` and assigns each to the lightest shard:

* shard 0: `A` → 10s
* shard 1: `B` + `C` → 6s + 4s = 10s

Reversing the file load order (`c b a` instead of the directory order) leaves
the result byte-for-byte identical apart from the recorded invocation and
timestamp: the sort keys are weight and the group id, never load order.

### Plan 2 — group C's estimate is missing

With no recorded history for C, its single example falls back to the default
estimate of 1s and is flagged `"estimated": true`. The LPT order is still
`A(10)`, `B(6)`, `C(1)`, and the assignment is unchanged:

* shard 0: `A` → 10s
* shard 1: `B(6)` + `C(1, estimated)` → 7s

The smallest public identity that explains both plans is the **group id**:
groups are ordered and tie-broken by their stable id, and each group always
keeps all of its examples. Removing C's timing changes only its weight, not
its identity or its position in the id tie-break, so C stays on shard 1 and
the partition moves in a predictable, explainable way rather than reshuffling.

## Drift detection

Before replaying, the verifier compares the archived plan to the live
candidates and reports specific differences:

* a changed filter fingerprint (tag/line filters changed since generation);
* missing groups — e.g. a tag-controlled example was removed, leaving its
  group with no runnable examples;
* unexpected groups;
* example-level changes inside a surviving group (missing/extra example ids).

On any drift the process exits with the configured failure code and runs
nothing; the missing group is not reassigned.

## Usage

```sh
# Producer: write a 2-shard plan using prior runtimes and the real tag filter.
ruby bin/rspec-shard generate \
  --plan work/plan.json --shards 2 --timing work/timing_full.json \
  -- spec --require spec_helper -t shardable

# Consumer, in a new process: replay shard 0 (then shard 1) with the same args.
ruby bin/rspec-shard replay --plan work/plan.json --shard 0 \
  -- spec --require spec_helper -t shardable
ruby bin/rspec-shard replay --plan work/plan.json --shard 1 \
  -- spec --require spec_helper -t shardable
```

## Tests

```sh
ruby -Ilib -I../rspec-core/lib -I../rspec-support/lib \
     -I../rspec-expectations/lib -I../rspec-mocks/lib \
     ../rspec-core/exe/rspec spec --require spec_helper
```

`spec/unit_spec.rb` covers the planner, timing and verifier logic;
`spec/acceptance_spec.rb` drives the CLI through real child processes to prove
the two-shard replay runs each example exactly once, runs group A's context
hooks once across the batch, and refuses/reports drift.
