# Exercise Resolution Explainer

This sub-package explains the *real* conclusion of a small type-class
resolution derivation.  It is built for Lean-style exercises where three steps
share one indexed type constructor (for example `Solve`) but are applied to
different indices (`Solve 4`, `Solve 7`, ...).

## Why a goal is more than a type name

`GoalKey` always carries the class name **and** every concrete index.  As a
result:

- `Solve 4` and `Solve 7` are never the same goal, even though the head name
  matches.
- A dependency cycle on index four is only reported against the four goal; an
  index-seven step reports the parameterised goal it actually returned to.
- An unrelated same-name visit (e.g. `Solve 9`) is not counted as a cycle.
- Cached closed evidence is keyed by the exact goal, so a proof closed inside
  a local scope can never make a different current goal look solvable.

## The four distinguishable outcomes

`ResolutionStatus` distinguishes every case in a single round:

- `SOLVED` — a fully closed piece of evidence was found and recorded.
- `PREMISE_MISMATCH` — a candidate matched the goal head but a premise could
  not be closed; a returned-to goal is exposed as `revisited_goal`.
- `NO_INSTANCE` — no candidate is in scope for the parameterised goal.
- `BUDGET_EXHAUSTED` — the step or depth budget ran out while the goal was
  still only partially checked.

## Local instances and historical evidence

Declare local candidates between `Resolver.enter_scope()` and
`Resolver.exit_scope()`.  A local candidate shadows outer candidates for the
same parameterised goal.  On exit the local candidate disappears, but evidence
it closed remains queryable through `Resolver.closed_evidence()` for the exact
goal it proved.  It is never reused to satisfy another goal.

## Re-confirming closed evidence with Lean

`LeanVerifier` renders a closed result back into Lean source and runs a real
`lean` executable.  `confirm()` appends an `inferInstance` assertion to the
caller's real exercise declarations; `confirm_self_contained()` builds a
minimal class/instance skeleton.  Only a Lean run without diagnostics is
reported as `confirmed`, so the tool's own bookkeeping cannot manufacture a
false solvable state.

## Minimal example

```python
from leanclient.exercise import (
    ExerciseRound, GoalKey, InstanceCandidate, ResolutionStatus, Resolver,
)

solve = "Solve"
four = GoalKey.of(solve, ["4"])
seven = GoalKey.of(solve, ["7"])

resolver = Resolver()
resolver.add_global(InstanceCandidate(
    name="instFour", head_name=solve, head_indices=("4",), premises=(seven,)))
resolver.add_global(InstanceCandidate(
    name="instSeven", head_name=solve, head_indices=("7",), premises=(four,)))

round_ = ExerciseRound(resolver=resolver)
step = round_.run_step("index-four", four)
assert step.status is ResolutionStatus.PREMISE_MISMATCH
assert step.revisited_goal == four
assert seven in step.evidence.necessary_dependencies()
```
