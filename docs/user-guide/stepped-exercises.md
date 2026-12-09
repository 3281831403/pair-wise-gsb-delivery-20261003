# Stepped Exercises: Telling the Four "No New Goal" Cases Apart

In a ladder-style exercise a candidate tactic sometimes produces no fresh goal. That
single observation has four completely different meanings, and treating them as one
makes automated proof search lose its place. The `lean_interact.stepped` module keeps
them separate.

## The Four Outcomes

[`TacticOutcome`](../api/stepped.md#lean_interact.stepped.TacticOutcome) is mutually
exclusive:

- `INAPPLICABLE`: the tactic ran and failed normally (unknown identifier, failed
  rewrite, ...). The current sub-goal stays valid.
- `BUDGET_EXHAUSTED`: Lean itself reported a deterministic timeout because its
  `maxHeartbeats` computation budget was spent. This is Lean's own limit, not a wall
  clock. The current sub-goal stays valid; retry with another candidate or a larger
  budget.
- `SESSION_TIMEOUT`: the outer Python-side wall-clock budget fired before any
  trustworthy response arrived. Nothing about the proof state is trusted, so the last
  trustworthy sub-goal is retained verbatim.
- `CLOSED`: the declaration was actually closed and the proof type-checks.
- `PROGRESSED`: the tactic applied and left at least one open sub-goal.

## Classification Trusts Lean's Limit Report, Not Console Text

A budget exhaustion can still print text before aborting. For example a `try`-guarded
tactic such as

```lean
set_option maxHeartbeats 80 in (trace "heavy-candidate-fired"; try omega)
```

emits the trace and returns an open-goal response even though the heartbeat budget was
spent. The classifier ([`classify_tactic`](../api/stepped.md#lean_interact.stepped.classify_tactic))
first looks for Lean's own markers (`deterministic timeout`, `heartbeats`), then falls
back to the explicit `maxHeartbeats` budget declared inside the tactic. Printed traces
never turn such an attempt into a closure.

## The Last Trustworthy Sub-Goal Is Never Overwritten

[`SteppedExercise`](../api/stepped.md#lean_interact.stepped.SteppedExercise) keeps a
cursor on the last trustworthy sub-goal:

- a `CLOSED` candidate is stored once in `closed_attempt` and is never replaced;
- a `SESSION_TIMEOUT` attempt has no usable proof state id, is stored in
  `last_untrusted_attempt`, and cannot move the cursor or overwrite the closure;
- `INAPPLICABLE` and `BUDGET_EXHAUSTED` attempts also leave the cursor untouched.

```python
from lean_interact import AutoLeanServer, LeanREPLConfig, start_exercise, TacticOutcome

server = AutoLeanServer(LeanREPLConfig())
exercise = start_exercise(server, "theorem ex : True := sorry")

attempt = exercise.try_candidate("exact unknown_name")
assert attempt.outcome is TacticOutcome.INAPPLICABLE
assert exercise.current_proof_state == exercise.initial_proof_state

closed = exercise.try_candidate("trivial")
assert closed.outcome is TacticOutcome.CLOSED and exercise.is_closed
```

## Confirming Closure Independently

Closure is verified from two angles. Lean's own response reports
`proof_status == "Completed"`, and
[`verify_compilation`](../api/stepped.md#lean_interact.stepped.verify_compilation)
compiles the full, sorry-free source as a standalone file with `lake env lean`. A
`sorry` only produces a warning and a zero exit code, so the helper also treats any
`uses \`sorry\`` message as a non-closure.

## Bounded Batches

[`run_batch`](../api/stepped.md#lean_interact.stepped.run_batch) advances many exercises
under two hard caps:

- `max_active` bounds the number of concurrently active proofs;
- `deadline` bounds the overall wall-clock time. When it is reached, unfinished items
  are recorded as `SESSION_TIMEOUT` without touching their trustworthy cursor, and
  control is handed back promptly.

Warm-session reuse keeps small, immediately closing lemmas cheap: running them through
the batch runner does not double their per-lemma cost relative to direct calls on the
same warm server.
