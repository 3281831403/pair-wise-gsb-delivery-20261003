::: lean_interact.compare
    options:
      heading_level: 1
      heading: "Proof State Comparison"
      show_symbol_type_heading: false
      members:
        - GoalComparator
        - GoalVerdict
        - GoalSignature
        - GoalMatch
        - StateComparison
        - compare_proof_states

---

## Notes on proof state comparison

- Comparison is semantic: goals are compared as closed statements inside the Lean
  session, not as pretty-printed text. Two goals that differ only in hypothesis names
  are `INTERCHANGEABLE`; goals that differ in local bindings or implicit instances are
  `DIFFERENT`.
- Each kernel check runs under a configurable heartbeat budget. When the budget is
  exhausted, the verdict for that pair is `UNKNOWN` and the Lean session stays
  responsive.
- Comparing never modifies the original proof states: no goal is solved and no
  unassigned metavariable is bound as a side effect.
- Reuse a single `GoalComparator` when comparing many states. Signatures and pairwise
  verdicts are cached, so repeated comparisons — in particular of explicitly renamed
  states — do not replay anything in the Lean session.
