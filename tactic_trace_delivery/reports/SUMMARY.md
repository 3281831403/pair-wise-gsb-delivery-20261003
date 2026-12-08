# Tactic trace delivery - verification summary (74875)

Generated: 2026-12-09T03:24:02 (elapsed 28.27s)

## Lean independent compilation

| File | Exit | OK | Duration |
| --- | --- | --- | --- |
| `BudgetStorm.lean` | 0 | True | 1.184s |
| `Equivalence.lean` | 0 | True | 0.989s |
| `TraceSamples.lean` | 0 | True | 1.104s |

## Requirement checks

| Check | Result | Detail |
| --- | --- | --- |
| lean compile: BudgetStorm.lean | PASS | exit=0 1.184s |
| lean compile: Equivalence.lean | PASS | exit=0 0.989s |
| lean compile: TraceSamples.lean | PASS | exit=0 1.104s |
| goal-only entry (tracing off) valid | PASS | 1.9837226867675781s, errors=0, warnings=0 |
| Equivalence: reverse theorem analyzed | PASS |  |
| Equivalence: rollback detected | PASS | outcome=rollback committed=arm1 |
| Equivalence: winning branch applies the top-level parity_bridge | PASS | committed closing step is `exact parity_bridge n h` |
| Equivalence: failed arm really produced two subgoals | PASS | decomposition goalsBefore=1 goalsAfter=2 |
| Equivalence: failed arm advanced the witness goal 2->1 | PASS |  |
| Equivalence: same-name fact resolves to the real top-level helper | PASS | selected=TacticTraceDelivery.parity_bridge; candidates=['TacticTraceDelivery.parity_bridge', '<local:parity_bridge>'] |
| Equivalence: failed attempt replay captures the type-mismatch error | PASS | Type mismatch |
| Equivalence: replay names the shadowing local parity_bridge mismatch | PASS | the rolled-back arm fails while using its local same-named parity_bridge against the equality goal |
| Python short record reopens the preserved failed attempt | PASS | observations=5 progression=20 |
| Equivalence: completion corresponds to the passing reverse proof | PASS | standalone lean compile exit=0; REPL command has no errors; arm1 goalsAfter=[] |
| TraceSamples: rollback sample outcome | PASS | outcome=rollback commit=arm1 |
| TraceSamples: rollback gated arm fails on the odd condition | PASS | Application type mismatch: The argument |
| BudgetStorm: 40 short attempts + winner branches | PASS | branches=41 committed=arm40 |
| BudgetStorm: budget emits explicit omission marker | PASS | omissions=[{'marker_type': 'aborted_step_observations_budget', 'scope': 'aborted_branch_substantive_steps', 'omitted_count': 28, 'retained_count': 12, 'budget': 12, 'reason': 'Trace budget reached; the committed branch a |
| BudgetStorm: committed winner branch fully retained under budget | PASS | winner steps=['omega'] |
| BudgetStorm: every short attempt keeps a branch summary | PASS | branch summaries=41 failed_attempts=40 |
| BudgetStorm: full record keeps all 40 failed substantive observations | PASS | total tree steps=128 |
| TraceSamples: first-success completes on the first arm | PASS | outcome=first_success commit=arm0 |
| TraceSamples: fallback arm is never evaluated (skipped) | PASS | [{'branch_id': 'arm1', 'arm_index': 1, 'outcome': 'skipped', 'evaluated': False, 'tactic': 'exact parity_cert_all n', 'goals_before_count': 0, 'goals_after_count': 0, 'closed': False, 'substantive_step_count': 0, 'fact_n |
| TraceSamples: macro expands to two distinct adjacent committed steps | PASS | macro_steps=[('step-017', 'have hmod✝ : n % 2 < 2 := Nat.mod_lt✝ n (by decide)', 'synthetic'), ('step-035', 'exact hmod✝', 'synthetic')] |
| TraceSamples: macro steps share synthetic position but are not merged | PASS | distinct step ids preserve adjacent macro steps with one shared synthetic range |
| pair: identical tactic body except the one condition | PASS | the two `first` blocks are byte-identical (108 chars) |
| pair: the single differing condition is hcond parity | PASS | rollback has hcond : n % 2 = 1; first-success has hcond : n % 2 = 0 |

## Records

- `reports/*.short.json` - compact branch-aware records returned to Python users
- `reports/*.full.json` - complete parsed step traces
- `reports/raw/*.raw.json` - untouched REPL responses
- `reports/raw/*.replay.json` - preserved failed-attempt replays with Lean diagnostics
- `reports/compile_report.json` - independent `lean.exe` compilation results
- `reports/goal_only.json` - plain goal-only entry with tracing off
