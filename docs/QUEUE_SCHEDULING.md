# Queue Scheduling Strategies

A worker polls several queues each round. When globs are used the expanded
member list can change between rounds as queues are created or deleted. This
document describes the two scheduling strategies and how their state behaves
across those changes.

## Strategies

### Strict priority (`:strict`, default; alias `:priority`)

The historical behavior. The expanded candidate list is probed in order
(named queues first, glob expansions appended alphabetically) and the first
queue that returns a job wins. If that first queue always has work, every
queue behind it waits. There is no per-queue state.

### Weighted round-robin (`:fair`; aliases `:weighted_round_robin`, `:wrr`)

Every queue has a positive weight (default `1`). The selector keeps a claim
counter per queue name and, on each round, probes the eligible queue with the
smallest `claims / weight` ratio (queue name breaks ties deterministically):

```
Rational(claims[queue], weight_for(queue))
```

Using `Rational` avoids floating-point drift over long-running workers.

## Real claims vs. "just looking"

The reservation block is the only place that pops from Redis. A block result
of `nil` means the queue was merely probed and was empty:

* No counter changes on an empty read.
* The selector simply moves to the next eligible queue in the same round.
* If every eligible queue is empty, `reserve` returns `nil`; no job is
  invented and the worker's normal idle/backoff path runs unchanged.
* Only a truthy block result - a genuine claim - increments that queue's
  counter.

This is what lets an occasionally-fed queue such as `slow` keep its turn:
being probed while empty costs it nothing, and when data arrives it is still
within one weight window of being selected.

## Why state is keyed by queue name, not array index

The expanded candidate array shifts whenever a glob gains or loses a member.
Storing a cursor as an array index would silently reassign quota: inserting
`early` before `fast` would make the index now point at a different queue and
wash out `slow`'s accumulated opportunities.

Instead, `WeightedRoundRobin` stores `claims` in a `Hash` keyed by the queue
name:

* **New member** - starts with zero claims and is immediately eligible; the
  existing queues' counters are untouched.
* **Removed member** - `#reconcile` deletes its counter on the next poll, so
  it does not pin memory and a queue that returns later restarts at zero.
* **Duplicate match** - the same queue produced by several globs is
  `uniq`-ed before selection, so it is probed at most once and holds exactly
  one counter.
* **Negation** - excluded queues never enter the candidate list, so the
  exclusion keeps holding even as other members change.

## Configuration reload, migration, expiration and restart

`Worker#configure_queue_scheduling(strategy:, weights:)` rebuilds the
selector. When both the previous and new fair selectors are weighted
round-robin, `WeightedRoundRobin#migrate` runs:

1. Every old counter whose queue is still in the expanded candidate list is
   copied onto the new selector (old cursor migration).
2. Counters for queues that left the configuration are dropped (expiration).
3. New weights take effect immediately against the preserved counters.

Switching to or from strict mode does not carry counters because strict mode
has no fairness state.

Cursors are in-memory, per-worker process state only. A process restart
deliberately starts fairness from zero; there is no cross-process cursor in
Redis, so workers never inherit another worker's (possibly stale) position.

## Configuration surface

Environment:

```
RESQUE_QUEUE_STRATEGY=fair
RESQUE_QUEUE_WEIGHTS='{"fast":2,"slow":1,"batch_*":3}'
```

Ruby:

```ruby
worker = Resque::Worker.new("fast", "slow")
worker.configure_queue_scheduling(
  strategy: :fair,
  weights: { "fast" => 2, "slow" => 1, "batch_*" => 3 }
)
```

Weight keys may be exact queue names or glob patterns containing `*`. An exact
entry always wins; otherwise the first matching glob in insertion order wins;
otherwise the weight is `1`.
