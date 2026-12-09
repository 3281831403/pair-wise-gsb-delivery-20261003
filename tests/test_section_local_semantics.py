"""
Checking selected Lean conclusions under their original section-local semantics.

The exercise sheet `tests/lean_files/order_relation_sheet.lean` contains a
`section FlippedOrder` in which a `local instance` gives the `≤` symbol a
flipped meaning and a `local infix` opens the notation `≼` only for a small
region.  A very short order lemma proved inside the section is silently
reinterpreted when extracted standalone: the same symbol then points to the
global `LE Nat` instance, i.e. to another relation.

The `SectionSnippetVerifier` implemented here answers, for a user-selected
conclusion of the sheet, whether it holds *under the semantics of the
section it was selected from*.  It does so by independently re-elaborating
the selection together with the section prelude (local instances, local
notation, previously constructed auxiliary lemmas) and by inspecting the
elaborated declaration: its pretty-printed type, the instance constant
actually used (revealed with `pp.all`), and whether the result is closed
(no errors, no remaining `sorry`).
"""

import hashlib
import os
import re
import unittest
from dataclasses import dataclass
from pathlib import Path

from lean_interact import Command, LeanREPLConfig, LeanServer, ProofStep
from lean_interact.interface import CommandResponse, LeanError, ProofStepResponse

SHEET_PATH = Path(__file__).parent / "lean_files" / "order_relation_sheet.lean"
SOURCE = SHEET_PATH.read_text(encoding="utf-8")

LOCAL_INSTANCE = "LocalScope.flipLE"
GLOBAL_INSTANCE = "instLENat"

# Tactics completing the unproved goals of the sheet, in order of appearance.
# The first one references the auxiliary lemma constructed in the section.
COMPLETIONS = [
    "exact Nat.le.step one_le_one",  # LocalScope.two_le_one, uses the section's auxiliary lemma
    "exact Nat.le.step two_le_one",  # LocalScope.three_le_one
    "exact Nat.le.step Nat.le.refl",  # one_le_two (global twin)
]


def make_config() -> LeanREPLConfig:
    """Build a REPL config, honoring a local REPL checkout for offline runs."""
    kwargs = {}
    local_repl = os.environ.get("LEAN_INTERACT_TEST_LOCAL_REPL")
    if local_repl:
        kwargs.update(local_repl_path=local_repl, build_repl=False)
    return LeanREPLConfig(**kwargs)


class CountingRunner:
    """Wraps a server and counts the number of REPL requests sent."""

    def __init__(self, server: LeanServer):
        self.server = server
        self.count = 0

    def run(self, request, **kwargs):
        self.count += 1
        return self.server.run(request, **kwargs)


@dataclass
class SnippetEvidence:
    """Evidence produced by an independent Lean compilation of a selection."""

    full_name: str
    type_pp: str | None
    explicit_type: str | None
    instance: str | None
    closed: bool

    @property
    def holds(self) -> bool:
        return self.closed

    def holds_under(self, expected_instance: str) -> bool:
        """Whether the conclusion holds with the expected relation instance."""
        return self.closed and self.instance == expected_instance


class SectionSnippetVerifier:
    """Independently checks selected conclusions of a Lean exercise sheet.

    Selections are re-elaborated together with the section prelude they were
    taken from, so section-local semantics (local instances, local notation,
    auxiliary lemmas) are preserved.  Evidence is cached by content
    fingerprint: editing unrelated parts of the sheet does not invalidate the
    evidence of an unaffected selection.
    """

    DECL_RE = re.compile(r"^\s*(?:theorem|lemma|def)\s+(\S+)")
    INSTANCE_RE = re.compile(r"@LE\.le\.\{[^}]*\}\s+Nat\s+([^\s()]+)")

    def __init__(self, runner: CountingRunner, source: str):
        self.runner = runner
        self.source = source
        self.completed_source = source
        self.file_env: int | None = None
        self._tactics: list[str] | None = None
        self._sorries = []
        self._evidence_cache: dict[str, SnippetEvidence] = {}

    # -- compiling the sheet and completing its open goals -----------------

    def compile_sheet(self) -> CommandResponse:
        resp = self.runner.run(Command(cmd=self.source, declarations=True))
        assert not isinstance(resp, LeanError), resp
        self._sorries = list(resp.sorries)
        return resp

    def complete_open_goals(self, tactics: list[str]) -> CommandResponse:
        """Complete the sheet's `sorry` goals and recompile the closed sheet."""
        self._tactics = tactics
        assert len(self._sorries) == len(tactics), f"expected {len(self._sorries)} tactics, got {len(tactics)}"
        replacements = []
        for sorry, tactic in zip(self._sorries, tactics):
            step = self.runner.run(ProofStep(proof_state=sorry.proof_state, tactic=tactic))
            assert isinstance(step, ProofStepResponse) and step.proof_status == "Completed", step
            replacements.append((sorry.start_pos, sorry.end_pos, tactic))
        lines = self.source.splitlines(keepends=True)
        for start, end, tactic in sorted(replacements, key=lambda r: (r[0].line, r[0].column), reverse=True):
            assert start.line == end.line, "only single-line sorries are supported"
            idx = start.line - 1
            lines[idx] = lines[idx][: start.column] + tactic + lines[idx][end.column :]
        self.completed_source = "".join(lines)
        resp = self.runner.run(Command(cmd=self.completed_source, declarations=True))
        assert not isinstance(resp, LeanError), resp
        assert not resp.sorries, "sheet still has open goals after completion"
        self.file_env = resp.env
        return resp

    def update_source(self, new_source: str) -> CommandResponse:
        """The user edited the sheet; recompile and re-complete it."""
        self.source = new_source
        self.compile_sheet()
        return self.complete_open_goals(self._tactics)

    # -- selections ---------------------------------------------------------

    def _lines(self) -> list[str]:
        return self.completed_source.splitlines()

    def declaration_line(self, marker: str, after_marker: str | None = None) -> int:
        """1-based line of the declaration containing `marker` in the completed sheet."""
        lines = self._code_lines(self._lines())
        start = self.declaration_line(after_marker) if after_marker else 0
        for idx in range(start, len(lines)):
            if marker in lines[idx]:
                return idx + 1
        raise ValueError(f"declaration marker not found: {marker!r}")

    @staticmethod
    def _code_lines(lines: list[str]) -> list[str]:
        """Strip line and block comments (block comments may nest)."""
        out = []
        depth = 0
        for line in lines:
            cleaned, i = [], 0
            while i < len(line):
                if depth == 0 and line.startswith("--", i):
                    break
                if line.startswith("/-", i):
                    depth, i = depth + 1, i + 2
                elif depth > 0 and line.startswith("-/", i):
                    depth, i = depth - 1, i + 2
                else:
                    if depth == 0:
                        cleaned.append(line[i])
                    i += 1
            out.append("".join(cleaned))
        return out

    def _namespace_prefix(self, line_no: int) -> list[str]:
        stack: list[tuple[str, str | None]] = []
        for line in self._code_lines(self._lines()[: line_no - 1]):
            if m := re.match(r"\s*namespace\s+([\w.]+)", line):
                stack.append(("namespace", m.group(1)))
            elif re.match(r"\s*section\b", line):
                stack.append(("section", None))
            elif re.match(r"\s*end\b", line) and stack:
                stack.pop()
        return [name for kind, name in stack if kind == "namespace"]

    def _full_name(self, line_no: int) -> str:
        decl = self.DECL_RE.match(self._lines()[line_no - 1])
        assert decl, f"no declaration on line {line_no}"
        short_name = decl.group(1)
        prefix = self._namespace_prefix(line_no)
        return ".".join([*prefix, short_name]) if prefix else short_name

    @staticmethod
    def _probe(full_name: str) -> str:
        return f"set_option pp.all true in\n#check @{full_name}\n"

    @staticmethod
    def _parse_explicit_type(message_data: str) -> str:
        # `full_name : <explicit type>`; the pretty printer may wrap lines
        # differently depending on the name length, so normalize whitespace.
        explicit = message_data.split(" : ", 1)[1] if " : " in message_data else message_data
        return " ".join(explicit.split())

    @classmethod
    def _instance_of(cls, explicit_type: str | None) -> str | None:
        if not explicit_type:
            return None
        m = cls.INSTANCE_RE.search(explicit_type)
        return m.group(1) if m else None

    def _evidence_from(self, resp, full_name: str, explicit_type: str | None = None) -> SnippetEvidence:
        if isinstance(resp, LeanError):
            return SnippetEvidence(full_name, None, None, None, closed=False)
        closed = not resp.sorries and all(m.severity != "error" for m in resp.messages)
        type_pp = None
        for decl in resp.declarations or []:
            if decl.full_name == full_name and decl.type is not None:
                type_pp = decl.type.pp
        if explicit_type is None:
            for msg in resp.messages:
                if msg.severity == "info" and msg.data.startswith(full_name + " :"):
                    explicit_type = self._parse_explicit_type(msg.data)
        return SnippetEvidence(full_name, type_pp, explicit_type, self._instance_of(explicit_type), closed)

    # -- independent checks --------------------------------------------------

    def check_selection(self, decl_line: int) -> SnippetEvidence:
        """Independently check one selected declaration under its section's semantics.

        The selection is re-elaborated on top of the sheet prefix it was taken
        from, so local instances, local notation and auxiliary lemmas of the
        section keep their meaning.  Results are cached by content fingerprint.
        """
        full_name = self._full_name(decl_line)
        snippet = "\n".join(self._lines()[:decl_line]) + "\n" + self._probe(full_name)
        key = hashlib.sha256(snippet.encode("utf-8")).hexdigest()
        if key not in self._evidence_cache:
            resp = self.runner.run(Command(cmd=snippet, declarations=True))
            self._evidence_cache[key] = self._evidence_from(resp, full_name)
        return self._evidence_cache[key]

    def check_batch(self, decl_lines: list[int]) -> list[SnippetEvidence]:
        """Check a batch of selections in a single REPL request.

        The completed sheet is sent once, followed by one probe per selection;
        doubling the number of goals does not repeat the sheet elaboration.
        """
        full_names = [self._full_name(line) for line in decl_lines]
        cmd = self.completed_source + "\n" + "".join(self._probe(name) for name in full_names)
        resp = self.runner.run(Command(cmd=cmd, declarations=True))
        assert not isinstance(resp, LeanError), resp
        probes = [m for m in resp.messages if m.severity == "info" and " : @LE.le" in m.data]
        assert len(probes) == len(full_names), f"missing probe answers: {probes!r}"
        return [
            self._evidence_from(resp, name, explicit_type=self._parse_explicit_type(probe.data))
            for name, probe in zip(full_names, probes)
        ]

    def check_text(self, text: str, decl_name: str) -> SnippetEvidence:
        """Check an extracted snippet standalone, without its section prelude.

        This is what a naive verifier does; it silently uses the global
        semantics.  Comparing the resulting evidence with the expected
        instance detects the semantic replacement.
        """
        resp = self.runner.run(Command(cmd=text + "\n" + self._probe(decl_name), declarations=True))
        return self._evidence_from(resp, decl_name)


class TestSectionLocalSemantics(unittest.TestCase):
    maxDiff = None

    @classmethod
    def setUpClass(cls):
        cls.server = LeanServer(make_config())
        cls.runner = CountingRunner(cls.server)

    def setUp(self):
        self.verifier = SectionSnippetVerifier(self.runner, SOURCE)

    def complete_sheet(self) -> CommandResponse:
        compile_resp = self.verifier.compile_sheet()
        self.assertEqual(len(compile_resp.sorries), len(COMPLETIONS))
        return self.verifier.complete_open_goals(COMPLETIONS)

    def test_open_goals_completed_and_sheet_closed(self):
        # The sheet as written still has unproved small goals.
        compile_resp = self.verifier.compile_sheet()
        self.assertEqual(len(compile_resp.sorries), 3)
        self.assertTrue(all(s.proof_state is not None for s in compile_resp.sorries))

        # After completing them, an independent Lean compilation of the sheet
        # is closed: no errors, no sorries, no `sorry` warnings.
        closed_resp = self.verifier.complete_open_goals(COMPLETIONS)
        self.assertEqual(closed_resp.sorries, [])
        self.assertEqual([m for m in closed_resp.messages if m.severity in {"error", "warning"}], [])

        # The declaration types of the two same-shape propositions, as
        # reported by the independent compilation.
        types = {d.full_name: d.type.pp for d in closed_resp.declarations if d.type is not None}
        self.assertEqual(types["LocalScope.two_le_one"], "(2 : Nat) ≤ 1")
        self.assertEqual(types["one_le_two"], "(1 : Nat) ≤ 2")

    def test_selection_checked_under_original_semantics(self):
        self.complete_sheet()
        evidence = self.verifier.check_selection(self.verifier.declaration_line("theorem two_le_one"))
        self.assertTrue(evidence.holds)
        self.assertEqual(evidence.type_pp, "(2 : Nat) ≤ 1")
        self.assertEqual(evidence.instance, LOCAL_INSTANCE)
        self.assertTrue(evidence.holds_under(LOCAL_INSTANCE))

        # The selection using the notation opened only for the section.
        evidence = self.verifier.check_selection(self.verifier.declaration_line("theorem three_le_one"))
        self.assertTrue(evidence.holds)
        self.assertEqual(evidence.type_pp, "(3 : Nat) ≼ 1")
        self.assertEqual(evidence.instance, LOCAL_INSTANCE)

    def test_explicit_type_sample_consistent(self):
        self.complete_sheet()
        notation_form = self.verifier.check_selection(
            self.verifier.declaration_line("theorem one_le_one", after_marker="section FlippedOrder")
        )
        explicit_form = self.verifier.check_selection(
            self.verifier.declaration_line("theorem one_le_one_explicit")
        )
        # The author switched to an explicit type inside the section; the local
        # semantics gives the same conclusion under both display forms.
        self.assertTrue(explicit_form.holds_under(LOCAL_INSTANCE))
        self.assertEqual(notation_form.explicit_type, explicit_form.explicit_type)

    def test_same_shape_pair_uses_different_relations(self):
        self.complete_sheet()
        local = self.verifier.check_selection(self.verifier.declaration_line("theorem two_le_one"))
        global_twin = self.verifier.check_selection(self.verifier.declaration_line("theorem one_le_two"))
        # Same-shape comparison propositions, but the actual relations differ.
        self.assertTrue(local.holds_under(LOCAL_INSTANCE))
        self.assertTrue(global_twin.holds_under(GLOBAL_INSTANCE))
        self.assertNotEqual(local.instance, global_twin.instance)

    def test_semantic_replacement_detected(self):
        self.complete_sheet()
        # The auxiliary lemma, extracted standalone: the global proposition
        # happens to be true as well, so it still compiles...
        lemma_text = "theorem one_le_one : (1 : Nat) ≤ 1 := Nat.le.refl"
        replaced = self.verifier.check_text(lemma_text, "one_le_one")
        self.assertTrue(replaced.closed)
        # ...but the same symbol now points to the other relation, which the
        # verifier detects through the instance actually used.
        self.assertEqual(replaced.instance, GLOBAL_INSTANCE)
        self.assertFalse(replaced.holds_under(LOCAL_INSTANCE))

        # Extracting the section's other conclusion standalone is caught too:
        # it is not even provable under the global relation.
        conclusion_text = "theorem two_le_one : (2 : Nat) ≤ 1 := Nat.le.step Nat.le.refl"
        replaced = self.verifier.check_text(conclusion_text, "two_le_one")
        self.assertFalse(replaced.closed)
        self.assertFalse(replaced.holds_under(LOCAL_INSTANCE))

    def test_global_declarations_used_as_usual(self):
        self.complete_sheet()
        # Normal invocation of a global declaration through the sheet's
        # environment, no section prelude needed.
        resp = self.runner.run(
            Command(cmd="theorem global_use : (1 : Nat) ≤ 2 := one_le_two", env=self.verifier.file_env)
        )
        self.assertFalse(isinstance(resp, LeanError))
        self.assertEqual([m for m in resp.messages if m.severity == "error"], [])
        probe = self.runner.run(Command(cmd="set_option pp.all true in\n#check @global_use", env=resp.env))
        self.assertIn(GLOBAL_INSTANCE, probe.messages[0].data)
        self.assertNotIn(LOCAL_INSTANCE, probe.messages[0].data)

    def test_notation_scoped_to_section(self):
        self.complete_sheet()
        # The notation was opened only for a small region: outside the section
        # it does not resolve, even in the sheet's own environment.
        resp = self.runner.run(
            Command(cmd="theorem out_of_scope : (3 : Nat) ≼ 1 := Nat.le.refl", env=self.verifier.file_env)
        )
        errors = [m for m in resp.messages if m.severity == "error"] if not isinstance(resp, LeanError) else [resp]
        self.assertTrue(errors, "the section-local notation unexpectedly resolved outside the section")

    def test_unrelated_edit_preserves_evidence(self):
        self.complete_sheet()
        evidence = self.verifier.check_selection(self.verifier.declaration_line("theorem two_le_one"))
        self.assertTrue(evidence.holds_under(LOCAL_INSTANCE))

        # The user edits an unrelated section after the selection.
        edited = SOURCE + (
            "\nsection Unrelated\n\n"
            "theorem five_le_five : (5 : Nat) ≤ 5 := Nat.le.refl\n\n"
            "end Unrelated\n"
        )
        closed_resp = self.verifier.update_source(edited)
        self.assertEqual(closed_resp.sorries, [])

        # The evidence of the selected segment is still valid: it is reused
        # without any additional REPL request.
        requests_before = self.runner.count
        reused = self.verifier.check_selection(self.verifier.declaration_line("theorem two_le_one"))
        self.assertEqual(self.runner.count, requests_before)
        self.assertEqual(evidence, reused)
        self.assertTrue(reused.holds_under(LOCAL_INSTANCE))

    def test_batch_checks_bounded_requests(self):
        self.complete_sheet()
        pair = [
            self.verifier.declaration_line("theorem two_le_one"),
            self.verifier.declaration_line("theorem three_le_one"),
        ]
        # Cross-check: batch evidence coincides with per-selection evidence.
        individual = [self.verifier.check_selection(line) for line in pair]

        requests_before = self.runner.count
        batched = self.verifier.check_batch(pair)
        self.assertEqual(self.runner.count, requests_before + 1)
        self.assertEqual(individual, batched)
        self.assertTrue(all(ev.holds_under(LOCAL_INSTANCE) for ev in batched))

        # Doubling the number of goals: still a single REPL request, the sheet
        # is not recompiled per goal.
        quad = pair + [
            self.verifier.declaration_line("theorem one_le_one", after_marker="section FlippedOrder"),
            self.verifier.declaration_line("theorem one_le_one_explicit"),
        ]
        batched = self.verifier.check_batch(quad)
        self.assertEqual(self.runner.count, requests_before + 2)
        self.assertEqual(len(batched), 4)
        self.assertTrue(all(ev.holds_under(LOCAL_INSTANCE) for ev in batched))


if __name__ == "__main__":
    unittest.main()
