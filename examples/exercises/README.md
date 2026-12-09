# Position-aware Lean exercises

This directory contains the reproducible local-`let` exercise scenario for
`pantograph.exercise.ExerciseCollector`.

- `local_let_exercise.lean` has two namespace branches. Both branches declare a
  display name `exercise`, but their source ranges, qualified names, and local
  `let value` bindings are independent. The selected holes are real
  `value = 3` and `value = 7` goals with the local values retained.
- `approx_without_local_let.lean` removes the local definition and generalizes
  the goal to `∀ value : Nat, value = 3`. Lean rejects this approximation.
- `accept_exercises.py` compares the extracted premises with the real tactic
  invocation evidence, proves both goals with `rfl`, loads a small helper
  lemma, restores that lemma into a temporary copy of the fixture, compiles
  the restored declaration with Lean, and checks changed local values.

Run the standalone acceptance check from the repository root:

```sh
python examples/exercises/accept_exercises.py
```

The same scenario is covered by `pantograph/test_exercise.py`:

```sh
pytest pantograph/test_exercise.py
```

The integration tests look for `pantograph/pantograph-repl.exe` on Windows or
`pantograph/pantograph-repl` on Unix. Set `PANTOGRAPH_REPL_EXE` to a built
Pantograph REPL path when running against a separate build.

A caller can collect one selected location without merging the other branch
into its evidence:

```python
from pantograph import ExerciseCollector, Server

server = Server(imports=["Init"], timeout=180)
collector = ExerciseCollector(server)
catalog = collector.index_file(
    "examples/exercises/local_let_exercise.lean"
)

left = collector.collect(
    catalog,
    collector.select(catalog, display_name="exercise", occurrence=0),
)
print(left.render())

finished = server.goal_tactic(left.state, "rfl")
print(server.goal_root(finished))
```

Use `collect_one(...)` for the one-call source/file path, or use
`index_file(...)`, `select(...)`, and `collect(...)` when several locations
from the same catalog are needed. The existing `Server.tactic_invocations`
file-view API remains the source of the real Lean invocation evidence.

`index_file` and `index_source` run the legacy whole-file invocation view by
default so each location carries the real `goalBefore` evidence. Pass
`with_invocations=False` (or the same keyword to `collect_one`) when only one
continuable goal is needed and the caller wants syntactic location selection
without that extra file-wide evidence pass; `collect` still sends only the
selected declaration's isolated context to the real REPL.
