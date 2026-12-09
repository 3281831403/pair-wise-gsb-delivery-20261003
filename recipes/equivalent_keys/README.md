# coq-equivalent-keys

This directory contains the course-segment scenario for distinguishing
category equivalence from exact original-key equality.

## Files

- `EquivalentKeys.v`: a clean Coq 8.20/Rocq-compatible exercise with the
  parity and modulo-3 category lemmas, the `4/6`, `4/7`, and `4/4` boundary
  checks, duplicate/zero/empty list cases, and actual filter computations.
- `course_material.json`: a two-segment report fixture. The parity segment and
  modulo-3 segment both use the category name `same_class`, but their accepted
  replacements differ.

The reusable Python engine and CLI live in
`alectryon/equivalent_keys.py`; regression tests live in
`tests/test_equivalent_keys.py`.

## Report states

- `category_only`: the keys preserve the segment-specific category and
  category-level count/signature, but the original numbers are not equal.
- `value_preserved`: the compared original values or exact filtered output are
  equal.
- `insufficient_evidence`: a rule or input is missing or an atom cannot be
  decided.
- `unsatisfiable_premises`: the candidate premises contradict the supplied
  concrete inputs; this is distinct from a false conclusion under satisfied
  premises.
- `counterexample`: the premises hold and the conclusion has a concrete
  counterexample.

Each result also contains independent `same_category` and `same_value`
propositions. Category truth is never used to infer exact-value truth.

## Commands

Process the checked-in course material:

```sh
python -m alectryon.equivalent_keys \
  recipes/equivalent_keys/course_material.json --pretty
```

Write a report and an exportable accepted-conclusion course entry:

```sh
python -m alectryon.equivalent_keys \
  recipes/equivalent_keys/course_material.json \
  --output report.json \
  --entry-output course-entry.json
```

Run the 100-declaration warm benchmark and 16 MiB evidence check:

```sh
python -m alectryon.equivalent_keys --benchmark --count 100
```

Compile the Coq exercise:

```sh
coqc -color no -quiet -q recipes/equivalent_keys/EquivalentKeys.v
```

Run the focused regression suite:

```sh
python -m pytest tests/test_equivalent_keys.py -q
```

The course-entry JSON is append-only and namespaces every accepted conclusion
by course, segment, rule id, rule version, and rule fingerprint. Loading it
into another exercise preserves old original-value conclusions even when a
later segment changes the classification rule or reuses a category name.
