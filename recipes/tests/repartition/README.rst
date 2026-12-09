Re-partitioning exercises across prose segments
================================================

These files exercise :mod:`alectryon.repartition`, which re-groups an already
Coq-annotated document into explanatory *segments* even when a single Coq
sentence is torn across two segments.

Files
-----

* ``list_lemma.v`` — one small list lemma (``app_nil_r``).  The same source is
  cut in three different ways in the tests; scheme ``C`` cuts inside a tactic
  right next to a newline comment.
* ``list_lemma_unfinished.v`` — the same proof without its closing ``Qed.``,
  used to check that open goals and the missing terminator position are kept
  instead of inventing a final conclusion.
* ``list_lemma_notation_gap.v`` — a source that uses ``++`` without loading the
  list notation; the small ``ensure_list_notations`` fix makes it compile.
* ``_ground_truth.py`` — runs the real prover (SerAPI) and writes
  ``ground_truth.json`` with each sentence's range, messages and goals.
* ``ground_truth.json`` — checked-in prover output consumed by the Coq-backed
  tests so they need no live prover on an ordinary run.
* ``test_repartition.py`` — pure invariant tests plus Coq/``coqc``-backed
  tests (the latter skip cleanly when the toolchain is unavailable).

Running
-------

::

   python test_repartition.py

To regenerate the golden annotation (needs ``coqc``/``sertop`` on ``PATH``)::

   python _ground_truth.py

Guarantees under test
---------------------

* Re-assembling every segment reproduces the original source byte for byte,
  including the pieces of any sentence that was split.
* A sentence's goals/messages appear only on the segment where it finishes; a
  segment that merely continues a sentence shows the prior, confirmed state and
  is explicitly labeled as part of that one command.
* Two different partitionings that share a boundary select exactly the same
  proof state, matching the per-sentence goals reported by real Coq.
* An unfinished proof keeps its last open goal and the missing-terminator
  offset; no final result is fabricated.
* After the small notation fix, the re-exported source compiles standalone with
  ``coqc``.
* The local-comment workspace is bounded to the current sentence's range and
  reset between exercises, so unrelated exercises never share comments.
