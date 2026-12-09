# Quota Recovery Review Kernel

This package models course quotas as natural numbers and keeps each recovery
conclusion bound to its exact input and premise.

## Semantics

For `(capacity, request)`, the displayed remainder uses total natural-number
subtraction:

```text
displayed_remaining = capacity - request       if request <= capacity
displayed_remaining = 0                        if request > capacity
```

The capacity-recovery check is:

```text
displayed_remaining + request == capacity
```

This equation is true exactly when `request <= capacity`.

| Input | Displayed remainder | State | Recovery conclusion |
| --- | ---: | --- | --- |
| `(4, 7)` | `0` | `unavailable` / `over_quota` | Not confirmed; `0 + 7 = 7 != 4` |
| `(7, 7)` | `0` | `available` / `exactly_exhausted` | Confirmed; `0 + 7 = 7` |
| `(0, 0)` | `0` | `available` / `exactly_exhausted` | Confirmed |
| `(0, 1)` | `0` | `unavailable` / `over_quota` | Not confirmed |
| `(5, 2)` | `3` | `available` / `positive_balance` | Confirmed; `3 + 2 = 5` |

Equal displayed remainders never merge inputs. Identity uses the canonical
`(capacity, request)` pair and SHA-256 fingerprint.

## Guarantees

- Every evaluation contains the real result, condition results, observations,
  evaluation ID, and round-local kernel state for one input.
- In-quota requests expose an independently recomputable recovery conclusion.
- Over-quota requests expose an explicit unavailable state even when their
  displayed remainder equals a legal example's remainder.
- Confirmed conclusions are append-only and remain bound to the original
  premise and exact input.
- A widened candidate that produces a counterexample is rejected and does not
  replace an earlier confirmed conclusion.
- Independent observations remain readable when one premise is false.
- The 200-request benchmark checks the 12-second readability limit and the
  16 MiB review-record limit.

## Command line

```powershell
python -m quota_recovery evaluate 4 7
python -m quota_recovery evaluate 7 7
python -m quota_recovery benchmark --count 200 --output-dir quota-recovery-output
```

The benchmark writes:

- `quota-recovery-records.jsonl`: one compact JSON record per request.
- `quota-recovery-learning-page.html`: dependency-free Chinese review page.
- `benchmark-report.json`: timing, size, counts, and invariant checks.

## Python API

```python
from quota_recovery import QuotaKernel, QuotaLedger, CandidateClaim, CandidateScope

kernel = QuotaKernel()
over_quota = kernel.evaluate(4, 7)
exact = kernel.evaluate(7, 7)

ledger = QuotaLedger()
ledger.evaluate((7, 7))
review = ledger.review_candidate(
    CandidateClaim(
        name="zero-remainder-wide-recovery",
        scope=CandidateScope.ZERO_DISPLAYED_REMAINING,
    ),
    [(4, 7), (7, 7)],
)
```

## Verification

```powershell
python -m pytest tests/unit/test_quota_recovery.py -q
```

The universal natural-number implication and the two canonical zero-remainder
examples are also machine-checked in `../formal/QuotaRecovery.lean` with Lean
4.33.1.
