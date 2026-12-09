# Course Auditing

Use `filter_sequence` when an exercise compares filtered outputs but the input
may contain duplicate values. The result keeps both the surviving values and
their original positions.

```python
from lean_interact import Candidate, CourseEntry, filter_sequence

samples = filter_sequence(
    [3, 8, 5, 8, 9],
    lambda value: value == 8,
    filter_id="keep-eights",
)

assert samples.values == (8, 8)
assert samples.indices == (1, 3)
```

A `CourseEntry` owns one input and one filter. It records accepted and rejected
candidates separately:

```python
entry = CourseEntry(
    [8, 9],
    lambda value: True,
    entry_id="exercise-1",
    filter_id="keep-all",
)

entry.add_candidate(Candidate([8, 9], candidate_id="in-order"))
entry.add_candidate(Candidate([9, 8], candidate_id="swapped"))

print(entry.accepted_candidates)
print(entry.rejected_candidates)
```

The rejected decision identifies the original samples whose order was reversed.
Order facts created with `order_facts` are scoped to the entry, input digest,
and filter key. A fact from another filter is rejected by
`CourseEntry.check_declaration`.

`CoursePortal` opens multiple entries. Entries remain independent even when
their filtered value tuples happen to be identical, so a failure in one entry
does not remove a relation established in another entry.
