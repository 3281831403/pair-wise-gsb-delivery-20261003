# Membership exercise: a boolean button, two ways

A record is a list of numeric identifiers.  The observer sees a boolean
button answering “does this number occur in the record?”, while the kernel
speaks in propositions.  This exercise keeps the two views honest in both
directions and mirrors them in an executable Python lookup pipeline.

## Coq: `membership_exercise.v`

- `memb` is the boolean button; `In` (from the standard library) is the
  inductive proposition of the same notion.
- `memb_reflect` proves `reflect (In x l) (memb x l)`, covering both the
  lit button (`ReflectT`, real evidence) and the unlit button
  (`ReflectF`, a derived negation rather than a leftover hypothesis).
- `memb_true_iff` and `memb_false_iff` expose the two directions
  separately.
- `mem_decide` packages the reflection as `{In x l} + {~ In x l}`, a
  `sumbool` that downstream tactics can branch on.  Both conclusions stay
  scoped to the record passed in.
- Worked examples cover the empty record, three distinct numbers, and a
  record containing repeated zeros (zero hits while another number misses).
- `cross_record_hit` and `cross_record_miss_scoped` state that positive
  evidence from one record is preserved across records and that a miss is
  never allowed to deny a match elsewhere.

Compile with the bundled Rocq toolchain:

```powershell
& 'F:\GSB\batches\lowlevel-formal-20261209\tools\rocq\bin\coqc.exe' membership/membership_exercise.v
```

## Python: `record_lookup.py`

The executable side distinguishes three verdicts instead of collapsing
everything onto one boolean:

- `Verdict.HIT` — the number occurs in the record;
- `Verdict.MISS` — a complete record was inspected and the number is absent;
- `Verdict.UNKNOWN` — the record is still open, so neither claim is
  supported yet; an undecidable query is never labelled as a miss.

`combine` / `lookup_across` merge several records: any hit wins, a miss
requires complete evidence from every record, and open questions remain
unknown.  `lookup_many` preserves the query order (including repeated
queries), and `supported_premises` returns only the settled premises.

```powershell
.venv\Scripts\python.exe membership\record_lookup.py
.venv\Scripts\python.exe membership\test_record_lookup.py
```

The test suite includes a 200-record batch asserting the order-preserving
contract, a 10-second wall-clock budget, and a 16 MiB peak allocation
budget; measured usage is well below both limits.
