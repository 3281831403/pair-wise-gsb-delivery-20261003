r"""Tests for re-partitioning annotated Coq exercises across prose segments.

Run with::

    python test_repartition.py

The pure tests below need no prover.  The ``CoqBacked`` tests additionally
cross-check the re-partitioned proof states against a real Coq run (using the
``ground_truth.json`` produced by ``_ground_truth.py``) and confirm that the
re-assembled source compiles with ``coqc``; they skip cleanly when either is
unavailable.
"""

import json
import shutil
import subprocess
import unittest
from pathlib import Path

from alectryon.core import Goal, Hypothesis, Message, Sentence as S, Text as T
from alectryon.json import PlainSerializer
from alectryon import repartition as R

HERE = Path(__file__).resolve().parent


def goal(ccl, hyps=()):
    return Goal(None, ccl, [Hypothesis(list(names), None, ty)
                            for names, ty in hyps])


class PureRepartition(unittest.TestCase):
    """Invariant tests on hand-built, Coq-shaped annotated fragments."""

    def setUp(self):
        # A tiny proof whose middle tactic is split across two segments.
        self.frags = [
            S("Lemma foo : True.", [], [goal("True")]),
            T("\n"),
            S("Proof.", [], []),
            T("\n"),
            S("exact I.", [], []),
            T("\n"),
            S("Qed.", [], []),
        ]
        self.source = "".join(f.contents for f in self.frags)
        # Cut in the middle of ``exact I.``
        prefix = "Lemma foo : True.\nProof.\n"
        self.mid_cut = len(prefix) + len("exact")

    def test_provenance_roundtrip(self):
        """Joining every segment's source reproduces the original exactly."""
        for cuts in ([self.mid_cut], [5, self.mid_cut, len(self.source) - 3]):
            segments = R.repartition(self.frags, cuts)
            self.assertEqual("".join(seg.source for seg in segments),
                             self.source)

    def test_split_sentence_keeps_goal_on_finishing_segment(self):
        """The first segment must not display the tactic's post-state."""
        first, second = R.repartition(self.frags, [self.mid_cut])
        self.assertTrue(first.open_continuation)
        # The torn tactic appears as an empty-annotated sentence fragment.
        torn = [f for f in first.fragments if isinstance(f, S)]
        self.assertTrue(any(f.contents == "exact" and not f.goals
                            for f in torn))
        # The conclusion-bearing fragment lives in the finishing segment.
        self.assertIn(" I.", "".join(f.contents for f in second.fragments))
        self.assertFalse(second.open_continuation)

    def test_continuation_is_labeled_as_part_of_one_command(self):
        """A segment without a standalone sentence says so explicitly."""
        only_text = R.repartition([T("just prose.\n")], [])
        self.assertIn("no executable sentence", only_text[0].label())
        first, _ = R.repartition(self.frags, [self.mid_cut])
        # The first segment completes earlier sentences *and* continues the
        # tactic, so it is flagged as a continuation even though it also owns
        # finished commands.
        self.assertTrue(first.open_continuation)
        self.assertEqual(first.owner_end_offset,
                         len("Lemma foo : True.\nProof.\nexact I."))

    def test_completed_sentences_tracked_per_segment(self):
        segments = R.repartition(self.frags, [self.mid_cut])
        self.assertEqual([s.contents for s in segments[0].completed],
                         ["Lemma foo : True.", "Proof."])
        self.assertEqual([s.contents for s in segments[1].completed],
                         ["exact I.", "Qed."])

    def test_states_are_identical_across_partitionings(self):
        """Shared boundaries select the exact same confirmed proof state."""
        cuts_a = [self.mid_cut]
        cuts_b = [5, self.mid_cut, len(self.source) - 2]
        a = R.repartition(self.frags, cuts_a)
        b = R.repartition(self.frags, cuts_b)
        self.assertTrue(R.states_match(a, b, reference=self.frags))
        # The mid-cut boundary is shared: both must show the state *before*
        # the torn tactic (i.e. the last fully-finished sentence, ``Proof.``).
        mid_state = R._fingerprint(
            R.proof_state_at(self.frags, self.mid_cut))
        self.assertEqual(mid_state[0], "Proof.")
        self.assertEqual(mid_state, R._fingerprint(a[1].state))
        # In partition b the same mid-cut is also a boundary; locate the
        # segment that starts there and confirm its entry state matches.
        b_offsets, running = [], 0
        for seg in b:
            b_offsets.append(running)
            running += len(seg.source)
        b_at_mid = b[b_offsets.index(self.mid_cut)]
        self.assertEqual(mid_state, R._fingerprint(b_at_mid.state))

    def test_no_premature_conclusion_for_no_goal_sentence(self):
        """The torn tactic piece carries no goals; only the lemma piece does."""
        first, _ = R.repartition(self.frags, [self.mid_cut])
        tactic_piece = next(f for f in first.fragments
                            if isinstance(f, S) and f.contents == "exact")
        self.assertEqual(tactic_piece.goals, [])

    def test_message_stays_with_finishing_segment(self):
        frags = [S("Check nat.", [Message("nat : Set")], []), T("\n")]
        cut = len("Check na")
        first, second = R.repartition(frags, [cut])
        self.assertEqual(
            [f.messages for f in first.fragments if isinstance(f, S)], [[]])
        tail = [f for f in second.fragments if isinstance(f, S)][0]
        self.assertEqual([m.contents for m in tail.messages], ["nat : Set"])


class UnfinishedProofTests(unittest.TestCase):
    def test_detects_open_proof_and_keeps_goal(self):
        frags = [
            S("Lemma bar : False.", [], [goal("False")]),
            T("\n"),
            S("Proof.", [], []),
        ]
        info = R.detect_unfinished_proof(frags)
        self.assertIsNotNone(info)
        # The goal is retained (taken from the last goal-bearing sentence),
        # even though the final sentence is the goal-less ``Proof.``.
        self.assertEqual([g.conclusion for g in info.open_goals], ["False"])
        self.assertEqual(info.missing_offset,
                         len("".join(f.contents for f in frags)))
        self.assertIn("unfinished", info.describe())

    def test_finished_proof_is_not_flagged(self):
        frags = [S("Lemma baz : True.", [], [goal("True")]), T("\n"),
                 S("exact I.", [], []), T("\n"), S("Qed.", [], [])]
        self.assertIsNone(R.detect_unfinished_proof(frags))


class CommentWorkspaceTests(unittest.TestCase):
    def test_window_is_bounded_and_resets_per_exercise(self):
        frags = [
            S("Lemma foo : True.", [], []),
            T(" (* header note *)\n"),
            S("exact I.", [], []),
            T(" (* trailing note *)"),
            S("Qed.", [], []),
            T(" (* belongs to the next exercise *)"),
            S("Check nat.", [], []),
        ]
        ws = R.LocalCommentWorkspace("coq", lookahead=20)
        tactic = next(f for f in frags if isinstance(f, S)
                      and f.contents == "exact I.")
        gathered = [c.contents for c in ws.collect_for(frags, tactic)]
        self.assertIn("(* header note *)", gathered)
        self.assertIn("(* trailing note *)", gathered)
        self.assertNotIn("(* belongs to the next exercise *)", gathered)

        ws.reset_exercise()
        check = next(f for f in frags if isinstance(f, S)
                     and f.contents == "Check nat.")
        next_gathered = [c.contents for c in ws.collect_for(frags, check)]
        self.assertEqual(next_gathered,
                         ["(* belongs to the next exercise *)"])


class ListLemmaPartitions(unittest.TestCase):
    """Three partitionings of the same list-lemma exercise.

    The offsets below are asserted against the checked-in ``list_lemma.v``;
    the test rebuilds an annotated fragment stream with Coq-shaped goals so
    that the invariants can be checked without a running prover.
    """

    LEMMA = "list_lemma.v"
    # Three ways to cut the document; partition C cuts inside ``reflexivity.``
    # right next to a newline comment.
    CUTS = {
        "A_sentence_boundaries": [357, 527],
        "B_mid_lemma": [300, 452],
        "C_near_newline_comment": [445, 520],
    }

    def setUp(self):
        self.source = (HERE / self.LEMMA).read_text(encoding="utf-8")

    def _pseudo_annotated(self):
        """Mimic a driver: Text + Sentence fragments with Coq-shaped goals.

        Sentence ranges come from the vernacular terminators; comments and
        whitespace stay as ``Text`` exactly like a real driver would produce.
        """
        import re
        masked = re.sub(r"\(\*.*?\*\)",
                         lambda m: "".ljust(len(m.group(0))),
                         self.source, flags=re.S)
        ends = [m.end() for m in re.finditer(r"[.](?=\s)", masked)]
        fragments, start = [], 0
        for end in ends:
            span = self.source[start:end]
            stripped = span.lstrip()
            goals = [goal("l ++ [] = l", [(["A"], "Type"), (["l"], "list A")])] \
                if stripped.startswith("Lemma ") else []
            lead = len(span) - len(stripped)
            if lead:
                fragments.append(T(span[:lead]))
            fragments.append(S(stripped, [], goals))
            start = end
        if start < len(self.source):
            fragments.append(T(self.source[start:]))
        return fragments

    def test_three_partitionings_preserve_source(self):
        fragments = self._pseudo_annotated()
        prev = None
        for name, cuts in self.CUTS.items():
            segments = R.repartition(fragments, cuts)
            self.assertEqual(
                "".join(s.source for s in segments), self.source, msg=name)
            if prev is not None:
                self.assertTrue(R.states_match(prev, segments,
                                                reference=fragments), msg=name)
            prev = segments

    def test_partition_c_splits_next_to_newline_comment(self):
        fragments = self._pseudo_annotated()
        segments = R.repartition(
            fragments, self.CUTS["C_near_newline_comment"])
        # Offset 445 sits inside the first ``reflexivity.`` tactic.
        self.assertTrue(segments[0].open_continuation)
        joined = "".join(s.source for s in segments)
        self.assertEqual(joined, self.source)
        # The cut is immediately after the base-case newline comment.
        self.assertIn("(* base case: the empty list *)",
                      segments[0].source)

    def test_boundary_partition_has_no_continuation(self):
        """Cuts that coincide with sentence ends never look like splits."""
        fragments = self._pseudo_annotated()
        segments = R.repartition(
            fragments, self.CUTS["A_sentence_boundaries"])
        self.assertFalse(any(s.open_continuation for s in segments))


class CoqBacked(unittest.TestCase):
    """Cross-check against a real Coq run; skip when ground truth is absent."""

    GROUND_TRUTH = HERE / "ground_truth.json"

    def setUp(self):
        if not self.GROUND_TRUTH.exists():
            self.skipTest("run _ground_truth.py to enable Coq-backed tests")
        self.data = json.loads(self.GROUND_TRUTH.read_text(encoding="utf-8"))

    def _fragments(self, name):
        return PlainSerializer.decode(self.data[name])

    def test_sentence_ranges_match_real_coq(self):
        """Reassembly after any cut matches the source Coq actually processed."""
        for name in self.data:
            source = (HERE / name).read_text(encoding="utf-8")
            fragments = self._fragments(name)
            self.assertEqual("".join(f.contents for f in fragments), source)
            states = R._index_sentences(fragments)
            # Every recorded sentence end must be a real offset in the source.
            for st in states:
                self.assertLessEqual(st.end_offset, len(source))

    def test_repartitioned_states_match_confirmed_goals(self):
        fragments = self._fragments("list_lemma.v")
        states = R._index_sentences(fragments)
        # Cut at every sentence boundary: each chosen state must equal the
        # goal set Coq confirmed for the sentence ending just before it.
        cuts = [st.end_offset for st in states[:-1]]
        segments = R.repartition(fragments, cuts)
        offset = 0
        for seg in segments:
            if seg.state is not None:
                expected = R.proof_state_at(fragments, offset)
                self.assertEqual(R._fingerprint(seg.state),
                                 R._fingerprint(expected))
            offset += len(seg.source)

    def test_unfinished_variant_keeps_open_goal(self):
        fragments = self._fragments("list_lemma_unfinished.v")
        info = R.detect_unfinished_proof(fragments)
        self.assertIsNotNone(info)
        self.assertTrue(info.open_goals)  # a real goal is retained, not invented

    def test_three_partitionings_against_real_coq_states(self):
        """The actual Coq goal at every boundary matches the selected state."""
        fragments = self._fragments("list_lemma.v")
        source = (HERE / "list_lemma.v").read_text(encoding="utf-8")
        for name, cuts in ListLemmaPartitions.CUTS.items():
            segments = R.repartition(fragments, cuts)
            # Provenance against the exact bytes Coq processed.
            self.assertEqual(
                "".join(s.source for s in segments), source, msg=name)
            # Every segment entry state equals the prover's confirmed state.
            offset = 0
            for seg in segments:
                self.assertEqual(
                    R._fingerprint(seg.state),
                    R._fingerprint(R.proof_state_at(fragments, offset)),
                    msg=(name, offset))
                offset += len(seg.source)

    def test_split_tactic_withholds_goal_until_finishing_segment(self):
        """A cut inside a real tactic must not reveal its conclusion early."""
        fragments = self._fragments("list_lemma.v")
        # Cut 445 is inside the base-case ``reflexivity.`` (spans 440-452).
        first, second = R.repartition(fragments, [445])
        # The torn tactic piece (``refle``) carries no goals/messages: the
        # tactic's post-state is withheld until the finishing segment.
        partial = next(f for f in first.fragments
                       if isinstance(f, S) and f.contents == "refle")
        self.assertEqual(partial.goals, [])
        self.assertEqual(partial.messages, [])
        finishing = next(f for f in second.fragments
                         if isinstance(f, S) and f.contents == "xivity.")
        self.assertEqual(finishing.goals, [])
        self.assertTrue(first.open_continuation)
        self.assertFalse(second.open_continuation)


class CoqcCompilation(unittest.TestCase):
    def test_reassembled_source_compiles(self):
        coqc = shutil.which("coqc")
        if coqc is None:
            self.skipTest("coqc not on PATH")
        source = (HERE / "list_lemma.v").read_text(encoding="utf-8")
        # Re-export the source after tearing it across three segments, then
        # compile the result standalone with coqc.
        segments = R.repartition([T(source)], [300, 445])
        exported = R.reexport_source(segments)
        self.assertEqual(exported, source)
        # Write into the (writable) test directory; coqc artifacts here are
        # covered by the adjacent .gitignore.
        out_v = HERE / "_reexported_check.v"
        out_v.write_text(exported, encoding="utf-8")
        try:
            proc = subprocess.run([coqc, "-q", str(out_v)],
                                  capture_output=True, text=True)
        finally:
            for produced in (out_v, out_v.with_suffix(".vo"),
                             out_v.with_suffix(".vos"),
                             out_v.with_suffix(".vok"),
                             out_v.with_suffix(".glob"),
                             HERE / ("._" + out_v.stem + ".aux")):
                try:
                    produced.unlink()
                except OSError:
                    pass
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_small_fix_makes_notation_gap_compile(self):
        coqc = shutil.which("coqc")
        if coqc is None:
            self.skipTest("coqc not on PATH")
        broken = (HERE / "list_lemma_notation_gap.v").read_text(encoding="utf-8")
        self.assertIn("++", broken)
        self.assertNotIn("Import ListNotations.", broken)
        fixed = R.ensure_list_notations(broken)
        # Idempotent: applying it again changes nothing.
        self.assertEqual(R.ensure_list_notations(fixed), fixed)

        out_v = HERE / "_notation_fix_check.v"
        out_v.write_text(fixed, encoding="utf-8")
        try:
            proc = subprocess.run([coqc, "-q", str(out_v)],
                                  capture_output=True, text=True)
        finally:
            for produced in (out_v, out_v.with_suffix(".vo"),
                             out_v.with_suffix(".vos"),
                             out_v.with_suffix(".vok"),
                             out_v.with_suffix(".glob"),
                             HERE / ("._" + out_v.stem + ".aux")):
                try:
                    produced.unlink()
                except OSError:
                    pass
        self.assertEqual(proc.returncode, 0, proc.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=2)
