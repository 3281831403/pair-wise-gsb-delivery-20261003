r"""Real-Coq checks for ``alectryon.json.GoalStore``.

To run::

   $ python goalstore_coq.py > goalstore_coq.py.out 2>&1
       # GoalStore Coq checks; produces ‘goalstore_coq.py.out’

(but make sure that the ROOT of this repo is in PYTHONPATH, and that
``sertop`` and ``coqc`` are on PATH)

The exercise document below mixes three situations:

- ``dup3``: three truly identical proof states (same hypotheses, same
  conclusion), which the store must deduplicate.
- ``two_branches``: a single lemma whose two branches bind a local natural
  number to zero (``m := 0``) and to a successor value (``m := 1``).  The two
  resulting states project to the same text (``m : nat |- m = 0``) but differ
  in the local definition's value, so replay must keep them apart.  The next
  step (``all: unfold m.``) actually unfolds the local definition, and the
  following ``reflexivity`` completes the zero branch only: the successor
  branch rejects the same candidate with its own premises.
"""

import json
import os
import shutil
import subprocess
import sys
import unittest

from pathlib import Path

def _find_tool(name):
    return shutil.which(name)

def _ensure_coqlib():
    """sertop needs COQLIB to locate the prelude; derive it from coqc."""
    if "COQLIB" not in os.environ and _find_tool("coqc"):
        coqlib = subprocess.check_output(["coqc", "-where"]).decode().strip()
        os.environ["COQLIB"] = coqlib

EXERCISE = """\
Lemma dup3 (n m : nat) (H : n = m) : n = m /\\ n = m /\\ n = m.
Proof.
repeat split.
Abort.
Lemma two_branches (b : bool) : let m := if b then 0 else 1 in m = 0.
Proof.
destruct b; cbv iota; intro m.
all: unfold m.
- reflexivity.
- Fail reflexivity.
Abort.
"""

class coq_goalstore(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not (_find_tool("sertop") and _find_tool("coqc")):
            raise unittest.SkipTest("sertop and coqc are required")
        _ensure_coqlib()
        from alectryon.core import Sentence
        from alectryon.json import GoalStore
        from alectryon.serapi import annotate
        cls.GoalStore = GoalStore
        cls.annotated = annotate([EXERCISE], fpath="goalstore_exercise.v")
        cls.sentences = [fr for fr in cls.annotated[0]
                         if isinstance(fr, Sentence)]
        cls.store = GoalStore.from_annotated(cls.annotated)
        # Save and restore: everything below replays from the saved JSON.
        cls.js = json.loads(json.dumps(cls.store.encode()))

    @classmethod
    def _goals_after(cls, prefix, occurrence=0):
        """Goals reported right after the `occurrence`-th sentence starting
        with `prefix`."""
        matches = 0
        for fr in cls.sentences:
            if fr.contents.startswith(prefix):
                if matches == occurrence:
                    return fr.goals
                matches += 1
        raise AssertionError("No sentence starting with {!r}".format(prefix))

    @classmethod
    def _source_of(cls, prefix):
        """Ordinal of the sentence starting with `prefix` in the document."""
        for i, fr in enumerate(cls.sentences):
            if fr.contents.startswith(prefix):
                return i
        raise AssertionError("No sentence starting with {!r}".format(prefix))

    @staticmethod
    def _projection(goal):
        """What a goal looks like once local definition values are hidden."""
        return (goal.conclusion,
                [(tuple(h.names), h.type) for h in goal.hypotheses])

    def test_truly_identical_states_deduplicate(self):
        goals = self._goals_after("repeat split.")
        self.assertEqual(len(goals), 3)
        for g in goals:
            self.assertEqual(g, goals[0]) # Truly identical proof states
        source = self._source_of("repeat split.")
        ids = [g["hyps"] for g in self.js["goals"] if g["source"] == source]
        self.assertEqual(len(ids), 3)
        self.assertTrue(all(i == ids[0] for i in ids)) # Shared hyp records
        # The whole document needs only 5 distinct hypothesis records:
        # [n m : nat] and [H : n = m] from dup3, [b : bool] from two_branches,
        # plus the local definitions m := 0 and m := 1.
        self.assertEqual(len(self.js["hypotheses"]), 5)
        self.assertEqual(self.js["dropped"], [])

    def test_projection_pair_stays_distinct(self):
        goals = self._goals_after("destruct b; cbv iota; intro m.")
        self.assertEqual(len(goals), 2)
        # The two branches project to the same text…
        self.assertEqual(self._projection(goals[0]), self._projection(goals[1]))
        self.assertEqual(goals[0].conclusion, "m = 0")
        # …but bind different values in their local definitions.
        bodies = {goals[0].hypotheses[0].body, goals[1].hypotheses[0].body}
        self.assertEqual(bodies, {"0", "1"})
        # The saved store replays the difference: distinct records, not merged.
        source = self._source_of("destruct b; cbv iota; intro m.")
        saved = [i for i, g in enumerate(self.js["goals"]) if g["source"] == source]
        self.assertEqual(len(saved), 2)
        hyps = [self.js["goals"][i]["hyps"] for i in saved]
        self.assertNotEqual(hyps[0], hyps[1])
        replayed = [self.GoalStore.decode_goal(self.js, i) for i in saved]
        self.assertEqual(replayed[0].hypotheses[0].body, "0")
        self.assertEqual(replayed[1].hypotheses[0].body, "1")
        self.assertEqual(replayed, goals)

    def test_completion_only_on_zero_branch(self):
        # The first bullet focuses the zero branch…
        first_bullet = self._goals_after("-", occurrence=0)
        self.assertEqual([g.hypotheses[0].body for g in first_bullet], ["0"])
        # …which `reflexivity` then completes (no goals left in focus)…
        self.assertEqual(self._goals_after("reflexivity."), [])
        # …while the successor branch is still open under the next bullet…
        second_bullet = self._goals_after("-", occurrence=1)
        self.assertEqual([g.hypotheses[0].body for g in second_bullet], ["1"])
        # …and rejects the same candidate on its own premises (`Fail` keeps
        # the session clean while checking this).
        still_open = self._goals_after("Fail reflexivity.")
        self.assertEqual(len(still_open), 1)
        self.assertEqual(still_open[0].conclusion, "1 = 0")

    def test_unfold_results_trace_to_branches(self):
        unfolded = self._goals_after("all: unfold m.")
        self.assertEqual(len(unfolded), 2)
        self.assertEqual([g.conclusion for g in unfolded], ["0 = 0", "1 = 0"])
        # After saving and reloading, each unfolded conclusion is still tied
        # to the branch whose local definition produced it: the records for
        # the two `m`s share a name but were not merged.
        source = self._source_of("all: unfold m.")
        saved = [i for i, g in enumerate(self.js["goals"]) if g["source"] == source]
        replayed = [self.GoalStore.decode_goal(self.js, i) for i in saved]
        for goal in replayed:
            hyp = goal.hypotheses[0]
            self.assertEqual(hyp.names, ["m"])
            # The unfolded conclusion comes from this very branch's `m`.
            self.assertEqual(goal.conclusion, "{} = 0".format(hyp.body))
        hyp_ids = {h for i in saved for h in self.js["goals"][i]["hyps"]}
        self.assertEqual(len(hyp_ids), 2) # Two distinct records named `m`

    def test_budget_exhaustion_marks_records(self):
        limited = self.GoalStore.from_annotated(self.annotated, budget=4)
        js = limited.encode()
        # The first 4 records ([n m : nat], [H : n = m], [b : bool], and the
        # zero branch's m := 0) fit; the successor branch's `m := 1` no
        # longer does, so every goal that mentions it is explicitly listed
        # as not fully preserved.
        self.assertEqual(len(js["hypotheses"]), 4)
        expected = [i for i, g in enumerate(self.store.goals)
                    if g is not None and any(h.body == "1" for h in g.hypotheses)]
        self.assertEqual(js["dropped"], expected)
        for idx in js["dropped"]:
            self.assertIsNone(js["goals"][idx]["hyps"])
            self.assertIsNotNone(js["goals"][idx]["conclusion"])
        for idx, g in enumerate(js["goals"]):
            if idx not in js["dropped"]:
                self.assertIsNotNone(g["hyps"])

    def test_restored_context_compiles_with_coqc(self):
        source = self._source_of("destruct b; cbv iota; intro m.")
        saved = [i for i, g in enumerate(self.js["goals"]) if g["source"] == source]
        zero, succ = (self.GoalStore.decode_goal(self.js, i) for i in saved)
        self.assertEqual(zero.hypotheses[0].body, "0")
        self.assertEqual(succ.hypotheses[0].body, "1")

        def compile_goal(goal, tactic, conclusion=None):
            if conclusion is not None:
                goal = goal._replace(conclusion=conclusion)
            ctx = self.GoalStore.coq_context(goal)
            script = "Goal {}.\nProof. intro m. {} Qed.\n".format(ctx, tactic)
            stem = "_goalstore_check_{}_{}".format(os.getpid(), compile_goal.counter)
            compile_goal.counter += 1
            scratch = Path(__file__).parent
            v = scratch / (stem + ".v")
            v.write_text(script)
            try:
                return subprocess.run(["coqc", str(v)],
                                      capture_output=True).returncode
            finally:
                for f in list(scratch.glob(stem + ".*")) + list(scratch.glob("." + stem + ".*")):
                    f.unlink(missing_ok=True)
        compile_goal.counter = 0

        # The zero branch's stored conclusion is completed by reflexivity.
        self.assertEqual(compile_goal(zero, "reflexivity."), 0)
        # The successor branch rejects the same candidate on its own premises…
        self.assertNotEqual(compile_goal(succ, "reflexivity."), 0)
        self.assertNotEqual(compile_goal(succ, "exact eq_refl."), 0)
        # …but its restored context is genuinely consumable: it accepts a
        # candidate that matches its own initial value (a successor).
        self.assertEqual(compile_goal(succ, "reflexivity.", conclusion="m = 1"), 0)

if __name__ == '__main__':
    import io as _io
    r = unittest.main(testRunner=unittest.TextTestRunner(stream=_io.StringIO()), exit=False).result
    for t, tb in [*r.failures, *r.errors]:
        print(f"FAIL: {t}\n{tb}")
    print("OK" if r.wasSuccessful() else "FAILED")
    sys.exit(not r.wasSuccessful())
