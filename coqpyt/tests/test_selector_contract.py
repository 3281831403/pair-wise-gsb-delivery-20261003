"""Tests for the contract-aware proof closing and reduction inspection.

The pure/parser tests run everywhere.  The end-to-end tests drive the real
CoqPyt/coq-lsp stack and are skipped when no ``coq-lsp`` binary is on
``PATH`` (the prepared Linux guest and CI provide it).
"""

import os
import shutil
import subprocess
import tempfile
import uuid
from pathlib import Path
from typing import Dict, List, Optional

import pytest

from coqpyt.coq.contracts import (
    BatchReductionReport,
    ClosureKind,
    ProofContract,
    ReductionStatus,
    build_reduction_result,
    contract_matches,
    closure_kind_from_text,
    parse_contract_markers,
    parse_compute_output,
    split_vernac_commands,
)
from coqpyt.coq.exceptions import ContractMismatchError, InvalidAddException
from coqpyt.coq.reduction import ReductionInspector, run_compute_query


RESOURCE_DIR = Path(__file__).resolve().parent / "resources" / "selector_contract"
SCRIPTS = RESOURCE_DIR / "scripts"


def coq_lsp_available() -> bool:
    return shutil.which(os.environ.get("COQPYT_COQ_LSP", "coq-lsp")) is not None


# ---------------------------------------------------------------------------
# Pure contract / parsing tests
# ---------------------------------------------------------------------------


class TestContractVocabulary:
    def test_coerce_contract_aliases(self):
        assert ProofContract.coerce("qed") is ProofContract.LOGICAL
        assert ProofContract.coerce("Qed") is ProofContract.LOGICAL
        assert ProofContract.coerce("logical") is ProofContract.LOGICAL
        assert ProofContract.coerce("defined") is ProofContract.REDUCIBLE
        assert ProofContract.coerce("Defined") is ProofContract.REDUCIBLE
        assert ProofContract.coerce("reducible") is ProofContract.REDUCIBLE
        assert ProofContract.coerce(ProofContract.REDUCIBLE) is ProofContract.REDUCIBLE
        with pytest.raises(ValueError):
            ProofContract.coerce("maybe")

    def test_terminators(self):
        assert ProofContract.LOGICAL.terminator == "Qed."
        assert ProofContract.REDUCIBLE.terminator == "Defined."

    def test_closure_detection(self):
        assert closure_kind_from_text("Qed.") is ClosureKind.QED
        assert closure_kind_from_text("\n  Defined.") is ClosureKind.DEFINED
        assert closure_kind_from_text("Admitted.") is ClosureKind.ADMITTED
        assert closure_kind_from_text("simpl. reflexivity.") is ClosureKind.UNKNOWN
        # The last terminator wins for a full script.
        text = "simpl.\nQed.\n"
        assert closure_kind_from_text(text) is ClosureKind.QED

    def test_strict_and_capability_matching(self):
        assert contract_matches(ProofContract.LOGICAL, ProofContract.LOGICAL)
        assert contract_matches(ProofContract.REDUCIBLE, ProofContract.REDUCIBLE)
        assert not contract_matches(ProofContract.REDUCIBLE, ProofContract.LOGICAL)
        assert not contract_matches(ProofContract.LOGICAL, ProofContract.REDUCIBLE)
        assert contract_matches(
            ProofContract.LOGICAL, ProofContract.REDUCIBLE, strict=False
        )
        assert not contract_matches(ProofContract.REDUCIBLE, ProofContract.LOGICAL, strict=False)
        assert not contract_matches(ProofContract.REDUCIBLE, None)


class TestCommandSplitter:
    def test_basic_commands(self):
        assert split_vernac_commands("simpl.\nreflexivity.\nQed.") == [
            "simpl.",
            "reflexivity.",
            "Qed.",
        ]

    def test_qualified_dots_are_not_boundaries(self):
        commands = split_vernac_commands("exact Nat.eqb (k mod 3) 0.")
        assert commands == ["exact Nat.eqb (k mod 3) 0."]

    def test_comments_and_strings(self):
        text = (
            "(* a comment with a dot. inside *)\n"
            "Definition s : string := \"a.b.c\".\n"
            "Lemma x : True. Proof. exact I. Qed."
        )
        commands = split_vernac_commands(text)
        assert len(commands) == 5
        # Leading comments stay attached to the following command so that
        # contract markers survive script insertion.
        assert commands[0].endswith("Definition s : string := \"a.b.c\".")
        assert "a comment with a dot." in commands[0]
        assert commands[1:] == [
            "Lemma x : True.",
            "Proof.",
            "exact I.",
            "Qed.",
        ]

    def test_nested_comments(self):
        text = "(* outer (* inner. *) still comment *)\nQed."
        commands = split_vernac_commands(text)
        assert len(commands) == 1
        assert commands[0].endswith("Qed.")
        assert "outer (* inner. *)" in commands[0]


class TestMarkersAndComputeParsing:
    def test_markers_from_fixtures(self):
        text = (
            (RESOURCE_DIR / "downstream_reducible.v").read_text(encoding="utf-8")
            + "\n"
            + (RESOURCE_DIR / "downstream_logical.v").read_text(encoding="utf-8")
        )
        markers = parse_contract_markers(text)
        assert markers["computed_witness"] is ProofContract.REDUCIBLE
        assert markers["logical_control_property"] is ProofContract.LOGICAL

    def test_alternate_marker_spelling(self):
        markers = parse_contract_markers(
            "(* @contract(defined) *)\nDefinition z : nat := 1."
        )
        assert markers["z"] is ProofContract.REDUCIBLE

    def test_parse_concrete_compute(self):
        body, ty, is_error = parse_compute_output("= 6\n: nat")
        assert body == "6"
        assert ty == "nat"
        assert is_error is False

    def test_parse_stuck_compute(self):
        message = "= let (x, _) := certified_selector in x\n: nat"
        body, ty, is_error = parse_compute_output(message)
        assert body is not None and "certified_selector" in body
        assert ty == "nat"
        assert is_error is False

    def test_parse_error_message(self):
        _, _, is_error = parse_compute_output(
            'The term "foo" has type "nat" while it is expected to have type "bool".'
        )
        assert is_error is True

    def test_classify_qed_and_defined(self):
        qed = build_reduction_result(
            "computed_witness",
            "= let (x, _) := certified_selector in x\n: nat",
            expected="6",
            stuck_names=["certified_selector"],
        )
        assert qed.status is ReductionStatus.STUCK
        assert qed.matches_expected is False
        assert qed.concrete is False

        defined = build_reduction_result(
            "computed_witness", "= 6\n: nat", expected="6"
        )
        assert defined.status is ReductionStatus.OK
        assert defined.matches_expected is True
        assert defined.concrete is True


# ---------------------------------------------------------------------------
# Fake-probe tests for the query engine and batch loop
# ---------------------------------------------------------------------------


class FakeDiagnostic:
    def __init__(self, message: str, line: int, severity: int = 2):
        self.message = message
        self.severity = severity
        self.range = type("R", (), {"start": type("P", (), {"line": line, "character": 0})(),
                                     "end": type("P", (), {"line": line, "character": 80})()})()


class FakeEndpoint:
    def __init__(self):
        self.timeout = 30
        self.diagnostics: Dict[str, List[FakeDiagnostic]] = {}


class FakeClient:
    def __init__(self, endpoint: FakeEndpoint):
        self.lsp_endpoint = endpoint


class FakeProbe:
    """Scripted _AuxFile-like probe for run_compute_query."""

    def __init__(self, message: Optional[str] = "= 6\n: nat", *, fail: Optional[Exception] = None,
                 delay: float = 0.0, uri_path: Optional[str] = None):
        self.path = uri_path or f"/tmp/fake-probe-{uuid.uuid4().hex}.v"
        self.coq_lsp_client = FakeClient(FakeEndpoint())
        self._content = ""
        self._message = message
        self._fail = fail
        self._delay = delay
        self.appended: List[str] = []
        self.truncated: List[str] = []
        self.changes = 0

    def append(self, text: str):
        self.appended.append(text)
        self._content += text

    def read(self) -> str:
        return self._content

    def truncate(self, text: str):
        self.truncated.append(text)
        index = self._content.rfind(text)
        if index >= 0:
            self._content = self._content[:index]

    def didChange(self):
        self.changes += 1
        if self._delay:
            import time
            time.sleep(self._delay)
        if self._fail is not None:
            raise self._fail
        uri = f"file://{self.path}"
        line = len(self._content.split("\n")) - 1
        if self._message is not None:
            severity = 1 if self._message.startswith("Error") else 2
            self.coq_lsp_client.lsp_endpoint.diagnostics[uri] = [
                FakeDiagnostic(self._message, line, severity)
            ]

    def get_diagnostics(self, keyword: str, search: str, line: int) -> Optional[str]:
        # Mimic _AuxFile.get_diagnostics enough for the engine's preferred path.
        if self._message is None:
            return None
        return self._message


class TestRunComputeQuery:
    def test_success_parses_value_and_cleans_marker(self):
        probe = FakeProbe("= 42\n: nat")
        result = run_compute_query(probe, "small_f3", expected="42")
        assert result.status is ReductionStatus.OK
        assert result.value == "42"
        assert result.matches_expected is True
        assert probe.appended[-1] == "\nCompute small_f3."
        assert probe.truncated and "Compute small_f3." in probe.truncated[-1]
        assert "Compute small_f3." not in probe.read()

    def test_timeout_becomes_budget_exceeded(self):
        from coqpyt.lsp.structs import ErrorCodes, ResponseError

        probe = FakeProbe(fail=ResponseError(ErrorCodes.ServerTimeout.value, "Server timeout"))
        result = run_compute_query(probe, "budget_probe", budget=0.2)
        assert result.status is ReductionStatus.BUDGET_EXCEEDED
        assert "timeout" in (result.error or "").lower()

    def test_builtin_timeout_also_budget(self):
        probe = FakeProbe(fail=TimeoutError())
        result = run_compute_query(probe, "budget_probe", budget=0.1)
        assert result.status is ReductionStatus.BUDGET_EXCEEDED

    def test_server_quit_is_unavailable(self):
        from coqpyt.lsp.structs import ErrorCodes, ResponseError

        probe = FakeProbe(fail=ResponseError(ErrorCodes.ServerQuit.value, "Server quit"))
        result = run_compute_query(probe, "small_f0")
        assert result.status is ReductionStatus.UNAVAILABLE

    def test_missing_diagnostic_is_unavailable(self):
        probe = FakeProbe(message=None)
        result = run_compute_query(probe, "ghost")
        assert result.status is ReductionStatus.UNAVAILABLE

    def test_error_diagnostic_is_error_status(self):
        probe = FakeProbe("Error: The term is not a definition")
        result = run_compute_query(probe, "bad")
        assert result.status is ReductionStatus.ERROR

    def test_budget_timeout_restores_endpoint_timeout(self):
        probe = FakeProbe("= 1\n: nat")
        endpoint = probe.coq_lsp_client.lsp_endpoint
        original = endpoint.timeout
        run_compute_query(probe, "small_f0", budget=0.5)
        assert endpoint.timeout == original


class TestInspectorBatchWithFakeProbe:
    def test_compute_many_reuses_probe_and_reports(self):
        inspector = ReductionInspector.__new__(ReductionInspector)
        inspector.timeout = 30
        inspector.budget = None
        inspector.coq_lsp_options = None
        inspector.workspace = None
        inspector.copy_file = True
        inspector.file_path = "dummy.v"
        inspector._session_id = "test"
        probe = FakeProbe("= 7\n: nat")
        inspector._aux = probe

        report = inspector.compute_many(["small_f0", ("small_f1", "7")])
        assert isinstance(report, BatchReductionReport)
        assert len(report.results) == 2
        assert report.by_name()["small_f0"].status is ReductionStatus.OK
        assert report.by_name()["small_f1"].matches_expected is True
        assert probe.changes == 2

    def test_budget_failure_triggers_probe_reset(self, monkeypatch):
        inspector = ReductionInspector.__new__(ReductionInspector)
        inspector.timeout = 30
        inspector.budget = None
        inspector.coq_lsp_options = None
        inspector.workspace = None
        inspector.copy_file = True
        inspector.file_path = "dummy.v"
        inspector._session_id = "test"
        probe = FakeProbe(fail=TimeoutError())
        inspector._aux = probe
        resets = {"count": 0}

        def fake_reset():
            resets["count"] += 1

        monkeypatch.setattr(inspector, "_reset_probe", fake_reset)
        result = inspector.compute("budget_probe", budget=0.01)
        assert result.status is ReductionStatus.BUDGET_EXCEEDED
        assert resets["count"] == 1


# ---------------------------------------------------------------------------
# Real coq-lsp end-to-end tests (guest / CI only)
# ---------------------------------------------------------------------------


def _copy_fixture_dir() -> Path:
    target = Path(tempfile.mkdtemp(prefix="coqpyt_selector_")) / "selector_contract"
    shutil.copytree(RESOURCE_DIR, target)
    return target


def _open_proof_file(path: Path, timeout: int = 90):
    from coqpyt.coq.proof_file import ProofFile

    return ProofFile(str(path), timeout=timeout, error_mode="strict")


@pytest.mark.skipif(not coq_lsp_available(), reason="coq-lsp binary not available on PATH")
class TestSelectorContractLSP:
    def test_default_step_flow_reaches_named_subgoal(self):
        work = _copy_fixture_dir()
        pf = _open_proof_file(work / "selector_base.v")
        try:
            pf.run()
            assert len(pf.open_proofs) == 1
            proof = pf.open_proofs[0]
            assert pf._proof_matches_name(proof, "certified_selector")
            assert pf.in_proof is True
            goals = pf.current_goals
            goal_text = repr(goals.goals.goals[0]) if goals and goals.goals and goals.goals.goals else ""
            assert "mod 3 = 0" in goal_text or "WitnessGood" in goal_text
        finally:
            pf.close()
            shutil.rmtree(work.parent, ignore_errors=True)

    @pytest.mark.parametrize(
        "script,contract,expect_concrete",
        [
            ("complete_direct_qed.v", ProofContract.LOGICAL, False),
            ("complete_direct_defined.v", ProofContract.REDUCIBLE, True),
            ("complete_abbrev_qed.v", ProofContract.LOGICAL, False),
            ("complete_abbrev_defined.v", ProofContract.REDUCIBLE, True),
            ("complete_nested_qed.v", ProofContract.LOGICAL, False),
            ("complete_nested_defined.v", ProofContract.REDUCIBLE, True),
        ],
    )
    def test_completion_variants_reproduce_downstream_behavior(
        self, script, contract, expect_concrete
    ):
        work = _copy_fixture_dir()
        pf = _open_proof_file(work / "selector_base.v")
        try:
            pf.run()
            completion = (SCRIPTS / script).read_text(encoding="utf-8")
            result = pf.complete_proof_script(
                name="certified_selector",
                script=completion,
                require_contract=contract,
            )
            assert result.accepted is True
            assert result.observed is contract
            assert len(pf.open_proofs) == 0
            assert any(pf._proof_matches_name(p, "certified_selector") for p in pf.proofs)

            # Introduce the computation-dependent downstream declaration
            # (the contract-marker target) in the live session.  The full
            # downstream_reducible.v also contains a concrete eq_refl
            # observation which is exercised separately below.
            pf.append_script(
                "Definition computed_witness : nat := proj1_sig certified_selector."
            )
            check = pf.check_target_contract(
                "computed_witness",
                producer="certified_selector",
                required=ProofContract.REDUCIBLE,
                expected="6",
                stuck_names=["certified_selector"],
            )
            if expect_concrete:
                assert check.accepted is True, check.reason
                assert check.reduction is not None
                assert check.reduction.status is ReductionStatus.OK
                assert check.reduction.value == "6"
            else:
                assert check.accepted is False
                assert check.reduction.status is ReductionStatus.STUCK
                with pytest.raises(ContractMismatchError):
                    pf.check_target_contract(
                        "computed_witness",
                        producer="certified_selector",
                        required=ProofContract.REDUCIBLE,
                        expected="6",
                        raise_on_mismatch=True,
                    )
        finally:
            pf.close()
            shutil.rmtree(work.parent, ignore_errors=True)

    def test_contract_entry_close_proof_defined_then_downstream_proof(self):
        work = _copy_fixture_dir()
        pf = _open_proof_file(work / "selector_base.v")
        try:
            pf.run()
            result = pf.close_proof(
                name="certified_selector",
                contract=ProofContract.REDUCIBLE,
                script="simpl.\nreflexivity.",
            )
            assert result.accepted is True
            assert result.closure is ClosureKind.DEFINED

            obs = pf.compute(
                "proj1_sig certified_selector", expected="6",
                stuck_names=["certified_selector"],
            )
            assert obs.status is ReductionStatus.OK
            assert obs.matches_expected is True

            # The next short proof consuming the result closes by reduction.
            steps = pf.append_script(
                (RESOURCE_DIR / "downstream_short_proof.v").read_text(encoding="utf-8")
            )
            assert steps
            assert pf.errors == []
            assert any(
                pf._proof_matches_name(p, "consume_selector_witness") for p in pf.proofs
            )

            # The full computation-dependent target file (marker + concrete
            # observation lemma) is accepted by the reducible ending.
            pf.append_script(
                (RESOURCE_DIR / "downstream_reducible.v").read_text(encoding="utf-8")
            )
            assert pf.errors == []
            assert any(
                pf._proof_matches_name(p, "computed_witness_is_six")
                for p in pf.proofs
            )
        finally:
            pf.close()
            shutil.rmtree(work.parent, ignore_errors=True)

    def test_logical_control_works_after_qed(self):
        work = _copy_fixture_dir()
        pf = _open_proof_file(work / "selector_base.v")
        try:
            pf.run()
            pf.close_proof(name="certified_selector", contract=ProofContract.LOGICAL)
            # Type-only control declaration is accepted by the logical ending.
            pf.append_script(
                (RESOURCE_DIR / "downstream_logical.v").read_text(encoding="utf-8")
            )
            assert pf.errors == []
            markers = pf.contract_markers()
            assert markers["logical_control_property"] is ProofContract.LOGICAL
            contract = pf.get_proof_contract(name="certified_selector")
            assert contract is ProofContract.LOGICAL
        finally:
            pf.close()
            shutil.rmtree(work.parent, ignore_errors=True)

    def test_qed_downstream_concrete_proof_is_rejected_by_coqpyt(self):
        work = _copy_fixture_dir()
        pf = _open_proof_file(work / "selector_base.v")
        try:
            pf.run()
            pf.complete_proof_script(
                name="certified_selector",
                script=(SCRIPTS / "complete_direct_qed.v").read_text(encoding="utf-8"),
                require_contract=ProofContract.LOGICAL,
            )
            with pytest.raises(InvalidAddException) as excinfo:
                pf.append_script(
                    (RESOURCE_DIR / "downstream_short_proof.v").read_text(encoding="utf-8")
                )
            messages = " ".join(d.message for d in excinfo.value.errors)
            assert "unify" in messages or "6" in messages
        finally:
            pf.close()
            shutil.rmtree(work.parent, ignore_errors=True)

    def test_batch_reduction_selected_functions(self):
        batch_path = RESOURCE_DIR / "reduction_batch.v"
        with ReductionInspector(str(batch_path), timeout=90) as inspector:
            report = inspector.compute_many(
                [
                    ("small_f0", "0"),
                    ("small_f1", "2"),
                    ("small_f2", "6"),
                    ("small_f3", "42"),
                    ("small_f4", "30"),
                    ("small_f5", "63"),
                    ("small_f6", "25"),
                    ("small_f7", "2"),
                    ("small_f8", "5"),
                    ("small_f9", "30"),
                ]
            )
        assert len(report.results) == 10
        for result in report.results:
            assert result.status is ReductionStatus.OK, f"{result.name}: {result.error}"
            assert result.matches_expected is True, (
                f"{result.name}: {result.value} != {result.expected}"
            )

    def test_batch_budget_status_is_explicit(self):
        batch_path = RESOURCE_DIR / "reduction_batch.v"
        with ReductionInspector(str(batch_path), timeout=90) as inspector:
            result = inspector.compute("peano_fib 26", budget=0.05)
        # On a slow/emulated machine the tiny budget must surface the
        # explicit status; on a very fast machine it may finish in time.
        assert result.status in (ReductionStatus.BUDGET_EXCEEDED, ReductionStatus.OK)
        if result.status is ReductionStatus.BUDGET_EXCEEDED:
            assert result.error
