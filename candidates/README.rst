Batch checking of Coq proof candidates
======================================

This package compares several *candidate proofs* for the same Coq exercise and
emits a Python-consumable report telling an operator which candidates can still
be used as samples, which are only useful as failure cases, and what messages
each verdict is based on.

Verdicts
--------

Every candidate gets exactly one verdict from ``checker.Verdict``:

* ``pass`` -- fully checked, no diagnostic above informational level;
* ``pass_with_warnings`` -- type-checks (e.g. a deprecation warning), so it is
  still a usable sample;
* ``fail`` -- a sentence raised an error; the failing sentence and the error
  are recorded and later sentences are not treated as checked;
* ``partial`` -- the driver stopped after delivering only some sentences; only
  the sentences actually returned are claimed;
* ``unchecked`` -- the candidate was never reached (the batch deadline expired
  or it was still queued at shutdown).

Each candidate is checked two independent ways: through an Alectryon driver
(SerAPI by default), which attributes messages to individual sentences, and
through the standalone ``coqc`` compiler. The report records both so the two
mechanisms can be compared.

Message interning
-----------------

Diagnostic text is stored once in a batch-wide ``messages`` table; candidates
reference entries by integer index. Two candidates that produce byte-identical
error text therefore share a single copy, while each keeps its own name and
declaration. ``read_report`` resolves the indices back to full text.

CLI
---

::

    python -m candidates.cli "candidates/exercises/midpoint/*.v" \
        --coqlib /path/to/rocq/lib/coq \
        --jobs 4 --deadline 60 --report report.json

``--jobs`` sets concurrency and ``--deadline`` the total wall-clock budget in
seconds; candidates past the budget are reported ``unchecked``. ``--quiet``
suppresses progress output without changing any verdict or recorded message.

Midpoint exercise
-----------------

``exercises/midpoint`` contains a bounded-rationals exercise: for ordered
endpoints ``a <= b`` over ``Q``, the midpoint ``(a + b) / 2`` stays inside the
closed interval ``[a, b]``.

* ``a_plain_pass`` -- warning-free proof;
* ``b_warning_pass`` -- same proof through a deprecated notation, passes with
  warnings;
* ``c_missing_helper_fail`` -- the ordered-endpoint hypothesis is removed and
  the needed non-negativity helper is missing, so it fails at the middle goal;
* ``d_equal_endpoints`` -- the ``a = b`` degenerate interval;
* ``e_swapped_endpoints`` -- the symmetric ``b <= a`` formulation;
* ``f_duplicate_error_alpha`` / ``g_duplicate_error_beta`` -- differently named
  declarations whose headline error text is identical.

Tests and benchmark
-------------------

::

    python -m candidates.tests.test_checker   # fakes, no Coq needed
    python -m candidates.tests.test_midpoint  # real SerAPI + coqc
    python -m candidates.bench.bench --count 105 --jobs 4

The benchmark reports elapsed time, peak Python allocation, and the message
de-duplication factor across roughly a hundred mixed pass/warning/fail
candidates.
