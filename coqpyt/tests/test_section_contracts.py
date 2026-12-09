import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from coqpyt.coq.context import FileContext
from coqpyt.coq.lsp.structs import FlecheDocument
from coqpyt.coq.proof_file import ProofFile
from coqpyt.coq.sections import (
    SectionContractInspector,
    check_contract_arguments,
    compare_contracts,
    parse_arguments_names,
    parse_lambda_binders,
    parse_printed_type,
    parse_section_declarations,
    parse_used_section_variables,
)
from coqpyt.coq.structs import Step, Term, TermType


RESOURCE_DIR = Path(__file__).resolve().parent / "resources"
HAS_COQ_LSP = shutil.which("coq-lsp") is not None and shutil.which("coqtop") is not None
HAS_COQC = shutil.which("coqc") is not None


FINAL_PRINT = """relation_preserve =
fun (A : Type) (relation : A -> A -> Prop) (predicate : A -> Prop)
  (inner_preserves : forall (R : A -> A -> Prop) (x y : A),
                     R x y -> predicate x -> predicate y)
  (x y : A) (edge : relation x y) (h_predicate : predicate x) =>
inner_preserves relation x y edge h_predicate
     : forall (A : Type) (relation : A -> A -> Prop) (predicate : A -> Prop),
       (forall (R : A -> A -> Prop) (x y : A),
        R x y -> predicate x -> predicate y) ->
       forall x y : A, relation x y -> predicate x -> predicate y

Arguments relation_preserve A%type_scope
  (relation predicate inner_preserves)%function_scope
  x y edge h_predicate
"""


EXTRA_FINAL_PRINT = """relation_preserve_with_extra =
fun (A : Type) (relation : A -> A -> Prop) (predicate : A -> Prop)
  (inner_preserves : forall (R : A -> A -> Prop) (x y : A),
                     R x y -> predicate x -> predicate y)
  (inner_extra_fact : Prop) (x y : A) (edge : relation x y)
  (h_predicate : predicate x) =>
let extra_fact := inner_extra_fact in
inner_preserves relation x y edge h_predicate
     : forall (A : Type) (relation : A -> A -> Prop) (predicate : A -> Prop),
       (forall (R : A -> A -> Prop) (x y : A),
        R x y -> predicate x -> predicate y) ->
       Prop -> forall x y : A, relation x y -> predicate x -> predicate y

Arguments relation_preserve_with_extra A%type_scope
  (relation predicate inner_preserves)%function_scope
  inner_extra_fact%type_scope x y edge h_predicate
"""


OPEN_PRINT = """relation_preserve =
fun (x y : A) (edge : relation x y) (h_predicate : predicate x) =>
inner_preserves relation x y edge h_predicate
     : forall x y : A, relation x y -> predicate x -> predicate y

Arguments relation_preserve x y edge h_predicate
relation_preserve uses section variables A relation predicate inner_preserves.
"""


FINAL_CHECK = """relation_preserve
     : forall (A : Type) (relation : A -> A -> Prop) (predicate : A -> Prop),
       (forall (R : A -> A -> Prop) (x y : A),
        R x y -> predicate x -> predicate y) ->
       forall x y : A, relation x y -> predicate x -> predicate y
"""


EXTRA_FINAL_CHECK = """relation_preserve_with_extra
     : forall (A : Type) (relation : A -> A -> Prop) (predicate : A -> Prop),
       (forall (R : A -> A -> Prop) (x y : A),
        R x y -> predicate x -> predicate y) ->
       Prop -> forall x y : A, relation x y -> predicate x -> predicate y
"""


OPEN_CHECK = """relation_preserve
     : forall x y : A, relation x y -> predicate x -> predicate y
"""


INNER_CLOSED_PRINT = """relation_preserve =
fun
  (inner_preserves : forall (R : A -> A -> Prop) (x y : A),
                     R x y -> predicate x -> predicate y)
  (x y : A) (edge : relation x y) (h_predicate : predicate x) =>
inner_preserves relation x y edge h_predicate
     : (forall (R : A -> A -> Prop) (x y : A),
        R x y -> predicate x -> predicate y) ->
       forall x y : A, relation x y -> predicate x -> predicate y

Arguments relation_preserve inner_preserves%function_scope
  x y edge h_predicate
relation_preserve uses section variables A relation predicate.
"""


INNER_CLOSED_CHECK = """relation_preserve
     : (forall (R : A -> A -> Prop) (x y : A),
        R x y -> predicate x -> predicate y) ->
       forall x y : A, relation x y -> predicate x -> predicate y
"""


EXTERNAL_CONDITIONS = [
    "A",
    "relation",
    "predicate",
    "preserves_rule",
    "x",
    "y",
    "edge",
    "h_predicate",
]
ALIASES = {"inner_preserves": "preserves_rule"}


def test_fleche_document_accepts_ast_field():
    range_data = {
        "start": {"line": 0, "character": 0},
        "end": {"line": 0, "character": 8},
    }
    ast = {"v": {"expr": ["VernacBeginSection", {"v": ["", "Test"]}]}}
    document = FlecheDocument.parse(
        {
            "spans": [{"range": range_data, "ast": ast}],
            "completed": {"status": "Yes", "range": range_data},
        }
    )
    assert document.spans[0].span == ast


def test_parse_section_declarations_handles_groups():
    declarations = parse_section_declarations("Context (A : Type) (x : A).")
    pairs = [(declaration.name, declaration.type_text) for declaration in declarations]
    assert pairs == [
        ("A", "Type"),
        ("x", "A"),
    ]

    declarations = parse_section_declarations("Hypotheses H1 H2 : P.")
    assert [declaration.name for declaration in declarations] == ["H1", "H2"]
    assert declarations[0].kind == "hypothesis"
    assert declarations[0].type_text == "P"

    declaration = parse_section_declarations("Let value : nat := 0.")[0]
    assert declaration.name == "value"
    assert declaration.type_text == "nat"
    assert declaration.definition == "0"


def test_parse_printed_contract():
    binders = parse_lambda_binders(FINAL_PRINT, "relation_preserve")
    assert [name for name, _ in binders] == [
        "A",
        "relation",
        "predicate",
        "inner_preserves",
        "x",
        "y",
        "edge",
        "h_predicate",
    ]
    assert dict(binders)["edge"] == "relation x y"
    assert "forall (A : Type)" in parse_printed_type(
        FINAL_CHECK, "relation_preserve"
    )
    assert parse_arguments_names(FINAL_PRINT, "relation_preserve") == [
        "A",
        "relation",
        "predicate",
        "inner_preserves",
        "x",
        "y",
        "edge",
        "h_predicate",
    ]
    assert parse_used_section_variables(OPEN_PRINT) == [
        "A",
        "relation",
        "predicate",
        "inner_preserves",
    ]
    assert parse_used_section_variables(INNER_CLOSED_PRINT) == [
        "A",
        "relation",
        "predicate",
    ]


class _MockStep(Step):
    def __init__(self, text, expression):
        super().__init__(text, text, None)
        self.expr = expression


def _section_context():
    context = FileContext("mock.v")
    context.expr = lambda step: step.expr
    steps = [
        _MockStep("Section Outer.", ["VernacBeginSection", {"v": ["", "Outer"]}]),
        _MockStep("Variable A : Type.", ["VernacDeclareVariable", {}]),
        _MockStep(
            "Variable relation : A -> A -> Prop.",
            ["VernacDeclareVariable", {}],
        ),
        _MockStep(
            "Variable predicate : A -> Prop.",
            ["VernacDeclareVariable", {}],
        ),
        _MockStep("Section Inner.", ["VernacBeginSection", {"v": ["", "Inner"]}]),
        _MockStep(
            "Hypothesis inner_preserves : forall x y, relation x y -> predicate x -> predicate y.",
            ["VernacDeclareVariable", {}],
        ),
        _MockStep(
            "Hypothesis inner_extra_fact : Prop.",
            ["VernacDeclareVariable", {}],
        ),
        _MockStep("Lemma relation_preserve.", ["VernacStartTheoremProof", ["Lemma"]]),
        _MockStep(
            "Lemma relation_preserve_with_extra.",
            ["VernacStartTheoremProof", ["Lemma"]],
        ),
        _MockStep("End Inner.", ["VernacEndSegment", {"v": ["", "Inner"]}]),
        _MockStep("End Outer.", ["VernacEndSegment", {"v": ["", "Outer"]}]),
    ]
    for step in steps[:7] + steps[9:]:
        context.process_step(step)

    def declared_names(step):
        if step.text == "Lemma relation_preserve.":
            return ["relation_preserve"]
        if step.text == "Lemma relation_preserve_with_extra.":
            return ["relation_preserve_with_extra"]
        return []

    context.declared_names = declared_names
    return context, steps


def test_context_tracks_section_declarations_and_rollback():
    context, steps = _section_context()
    assert context.section_path == []
    assert len(context.section_frames) == 2
    assert [frame.path for frame in context.section_frames] == [
        ("Outer",),
        ("Outer", "Inner"),
    ]

    context.undo_step(steps[10])
    context.undo_step(steps[9])
    assert context.section_path == ["Outer", "Inner"]
    assert context.get_term("inner_preserves").text.startswith("Hypothesis")

    context.process_step(steps[9])
    context.process_step(steps[10])
    assert context.section_path == []
    assert context.get_term("A") is None
    assert context.get_term("inner_preserves") is None

    rewind = [
        steps[10],
        steps[9],
        steps[6],
        steps[5],
        steps[4],
        steps[3],
        steps[2],
        steps[1],
        steps[0],
    ]
    for step in rewind:
        context.undo_step(step)
    assert context.section_path == []
    assert context.section_frames == []

    for step in steps[:7] + steps[9:]:
        context.process_step(step)
    assert context.section_path == []
    assert len(context.section_frames) == 2


def test_query_name_resolves_module_member_without_overwriting_sibling():
    first = Term(
        Step("Lemma relation_preserve.", "Lemma relation_preserve.", None),
        TermType.LEMMA,
        "mock.v",
        ["FirstModule"],
    )
    second = Term(
        Step("Lemma relation_preserve.", "Lemma relation_preserve.", None),
        TermType.LEMMA,
        "mock.v",
        ["SecondModule"],
    )
    terms = {
        "FirstModule.relation_preserve": first,
        "SecondModule.relation_preserve": second,
    }

    class ModuleContext:
        def __init__(self):
            self.terms = terms

        def get_term(self, name):
            return self.terms.get(name)

    inspector = SectionContractInspector(
        SimpleNamespace(context=ModuleContext())
    )
    assert (
        inspector._coq_query_name("FirstModule.relation_preserve")
        == "FirstModule.relation_preserve"
    )
    assert (
        inspector._coq_query_name("SecondModule.relation_preserve")
        == "SecondModule.relation_preserve"
    )

    single_inspector = SectionContractInspector(
        SimpleNamespace(
            context=SimpleNamespace(
                terms={"FirstModule.relation_preserve": first},
                get_term=lambda name: (
                    first if name == "FirstModule.relation_preserve" else None
                ),
            )
        )
    )
    assert (
        single_inspector._coq_query_name("relation_preserve")
        == "FirstModule.relation_preserve"
    )


def test_section_local_name_shadows_and_then_restores_global_term():
    context = FileContext("mock.v")
    global_term = Term(
        Step("Definition A := True.", "Definition A := True.", None),
        TermType.DEFINITION,
        "mock.v",
        [],
    )
    context.update({"A": global_term})
    begin = _MockStep("Section Scope.", ["VernacBeginSection", {"v": ["", "Scope"]}])
    declaration = _MockStep("Variable A : Type.", ["VernacDeclareVariable", {}])
    end = _MockStep("End Scope.", ["VernacEndSegment", {"v": ["", "Scope"]}])
    context.expr = lambda step: step.expr

    context.process_step(begin)
    context.process_step(declaration)
    assert context.get_term("A").text == "Variable A : Type."

    context.process_step(end)
    assert context.get_term("A") == global_term


class _FakeProofFile:
    def __init__(self, context, steps, mode="closed"):
        self.context = context
        self.steps = steps
        self.steps_taken = len(steps)
        self.proofs = []
        self.open_proofs = []
        self.mode = mode
        self.query_calls = 0
        self.last_queries = None

    def query_coq_messages(self, queries):
        self.query_calls += 1
        self.last_queries = list(queries)
        messages = {}
        for keyword, name in queries:
            if keyword == "Print":
                if self.mode == "open":
                    messages[(keyword, name)] = OPEN_PRINT
                elif self.mode == "inner-closed":
                    messages[(keyword, name)] = INNER_CLOSED_PRINT
                elif name == "relation_preserve_with_extra":
                    messages[(keyword, name)] = EXTRA_FINAL_PRINT
                else:
                    messages[(keyword, name)] = FINAL_PRINT
            else:
                if self.mode == "open":
                    messages[(keyword, name)] = OPEN_CHECK
                elif self.mode == "inner-closed":
                    messages[(keyword, name)] = INNER_CLOSED_CHECK
                elif name == "relation_preserve_with_extra":
                    messages[(keyword, name)] = EXTRA_FINAL_CHECK
                else:
                    messages[(keyword, name)] = FINAL_CHECK
        return messages

    def get_goals_at(self, position):
        return None


def test_contract_maps_arguments_to_section_identities():
    context, steps = _section_context()
    proof_file = _FakeProofFile(context, steps)
    inspector = SectionContractInspector(proof_file)
    contracts = inspector.snapshots(
        ["relation_preserve", "relation_preserve_with_extra"],
        include_goal=False,
    )
    primary, extra = contracts

    assert inspector.query_batches == 1
    assert inspector.query_commands == 4
    assert proof_file.query_calls == 1
    bookkeeping = inspector.bookkeeping()
    assert bookkeeping["section_frames"] == 2
    assert bookkeeping["section_declarations"] == 5

    assert primary.state == "all-sections-closed"
    assert primary.callable_names == [
        "A",
        "relation",
        "predicate",
        "inner_preserves",
        "x",
        "y",
        "edge",
        "h_predicate",
    ]
    inner = primary.argument("inner_preserves")
    assert inner.kind == "section-hypothesis"
    assert inner.scope == "Outer.Inner"
    assert "section:" in inner.identity
    assert primary.required_section_variables == [
        "A",
        "relation",
        "predicate",
        "inner_preserves",
    ]
    edge = primary.argument("edge")
    assert edge.kind == "declaration-binder"
    assert edge.scope == "Outer.Inner"
    assert "declaration:relation_preserve" in edge.identity

    delta = compare_contracts(primary, extra)
    assert delta.added_arguments == ["inner_extra_fact"]
    assert not delta.compatible

    assert check_contract_arguments(
        primary, EXTERNAL_CONDITIONS, aliases=ALIASES
    ).compatible
    extra_check = check_contract_arguments(
        extra, EXTERNAL_CONDITIONS, aliases=ALIASES
    )
    assert not extra_check.compatible
    assert extra_check.missing_arguments == ["inner_extra_fact"]


def test_open_section_contract_keeps_pending_arguments():
    context, steps = _section_context()
    context.undo_step(steps[10])
    context.undo_step(steps[9])
    proof_file = _FakeProofFile(context, steps, mode="open")
    contract = SectionContractInspector(proof_file).snapshots(
        ["relation_preserve"], include_goal=False
    )[0]
    assert contract.state == "section-open"
    assert contract.callable_names == ["x", "y", "edge", "h_predicate"]
    assert [
        argument.name for argument in contract.pending_section_arguments
    ] == ["A", "relation", "predicate", "inner_preserves"]
    assert contract.exported_type is None


def test_closed_inner_section_keeps_outer_variables_pending():
    context, steps = _section_context()
    context.undo_step(steps[10])
    proof_file = _FakeProofFile(context, steps, mode="inner-closed")
    contract = SectionContractInspector(proof_file).snapshots(
        ["relation_preserve"], include_goal=False
    )[0]
    assert contract.state == "section-closed"
    assert contract.callable_names == [
        "inner_preserves",
        "x",
        "y",
        "edge",
        "h_predicate",
    ]
    assert [
        argument.name for argument in contract.pending_section_arguments
    ] == ["A", "relation", "predicate"]
    assert contract.required_section_variables == [
        "inner_preserves",
        "A",
        "relation",
        "predicate",
    ]


def _coqc_text(result: subprocess.CompletedProcess) -> str:
    return (result.stdout or "") + "\n" + (result.stderr or "")


def _state_probe(source: str, state: str, with_extra: bool = False) -> str:
    inner_end = "  End InnerRelation."
    if state == "open":
        prefix = source[: source.index(inner_end)]
    elif state == "inner_closed":
        prefix = source[: source.index(inner_end) + len(inner_end)]
    else:
        prefix = source
    queries = "\nPrint relation_preserve.\n"
    if with_extra:
        queries += "\nPrint relation_preserve_with_extra.\n"
    return prefix + queries


@pytest.mark.skipif(not HAS_COQC, reason="coqc is required for real Coq checks")
def test_real_coqc_three_states_and_downstream_contracts(tmp_path):
    main_source = (RESOURCE_DIR / "test_section_closure.v").read_text(encoding="utf-8")
    main_v = tmp_path / "section_contract_main.v"
    other_v = tmp_path / "section_contract_other.v"
    main_v.write_text(main_source, encoding="utf-8")
    shutil.copy(RESOURCE_DIR / "test_section_closure_other.v", other_v)

    compiled_main = subprocess.run(
        ["coqc", "-q", str(main_v)],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert compiled_main.returncode == 0, _coqc_text(compiled_main)
    compiled_other = subprocess.run(
        ["coqc", "-q", str(other_v)],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert compiled_other.returncode == 0, _coqc_text(compiled_other)

    expected_states = {
        "open": (
            ["x", "y", "edge", "h_predicate"],
            ["A", "relation", "predicate", "inner_preserves"],
        ),
        "inner_closed": (
            ["inner_preserves", "x", "y", "edge", "h_predicate"],
            ["A", "relation", "predicate"],
        ),
        "full": (
            [
                "A",
                "relation",
                "predicate",
                "inner_preserves",
                "x",
                "y",
                "edge",
                "h_predicate",
            ],
            [],
        ),
    }
    for state, (expected_binders, expected_used) in expected_states.items():
        probe = tmp_path / f"state_{state}.v"
        probe.write_text(
            _state_probe(main_source, state, with_extra=(state == "full")),
            encoding="utf-8",
        )
        result = subprocess.run(
            ["coqc", "-q", str(probe)],
            capture_output=True,
            text=True,
            timeout=120,
        )
        output = _coqc_text(result)
        binders = [
            name for name, _ in parse_lambda_binders(output, "relation_preserve")
        ]
        assert binders == expected_binders, (state, binders)
        assert parse_used_section_variables(output) == expected_used, state

    full_output = _coqc_text(
        subprocess.run(
            ["coqc", "-q", str(tmp_path / "state_full.v")],
            capture_output=True,
            text=True,
            timeout=120,
        )
    )
    extra_binders = [
        name
        for name, _ in parse_lambda_binders(
            full_output, "relation_preserve_with_extra"
        )
    ]
    assert extra_binders == [
        "A",
        "relation",
        "predicate",
        "inner_preserves",
        "inner_extra_fact",
        "x",
        "y",
        "edge",
        "h_predicate",
    ]

    positive = tmp_path / "positive_original_contract.v"
    positive.write_text(
        """Require Import section_contract_main.

Section DownstreamOriginalContract.
  Variable A : Type.
  Variable relation : A -> A -> Prop.
  Variable predicate : A -> Prop.
  Hypothesis preserves_rule :
    forall (R : A -> A -> Prop) (x y : A),
      R x y -> predicate x -> predicate y.

  Lemma downstream_uses_first (x y : A)
      (edge : relation x y) (h_predicate : predicate x) : predicate y.
  Proof.
    exact (relation_preserve A relation predicate preserves_rule
             x y edge h_predicate).
  Qed.
End DownstreamOriginalContract.
""",
        encoding="utf-8",
    )
    positive_result = subprocess.run(
        ["coqc", "-q", "-R", str(tmp_path), "", str(positive)],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert positive_result.returncode == 0, _coqc_text(positive_result)

    negative = tmp_path / "negative_extra_contract.v"
    negative.write_text(
        """Require Import section_contract_main.

Section DownstreamExtraContract.
  Variable A : Type.
  Variable relation : A -> A -> Prop.
  Variable predicate : A -> Prop.
  Hypothesis preserves_rule :
    forall (R : A -> A -> Prop) (x y : A),
      R x y -> predicate x -> predicate y.

  Lemma downstream_rejects_extra (x y : A)
      (edge : relation x y) (h_predicate : predicate x) : predicate y.
  Proof.
    exact (relation_preserve_with_extra A relation predicate preserves_rule
             x y edge h_predicate).
  Qed.
End DownstreamExtraContract.
""",
        encoding="utf-8",
    )
    negative_result = subprocess.run(
        ["coqc", "-q", "-R", str(tmp_path), "", str(negative)],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert negative_result.returncode != 0
    negative_output = _coqc_text(negative_result)
    assert "Prop" in negative_output
    assert "expected to have type" in negative_output

    other_probe = tmp_path / "other_probe.v"
    other_source = (RESOURCE_DIR / "test_section_closure_other.v").read_text(
        encoding="utf-8"
    )
    other_probe.write_text(
        other_source
        + "\nPrint IndependentRelationContract.relation_preserve.\n",
        encoding="utf-8",
    )
    other_result = subprocess.run(
        ["coqc", "-q", str(other_probe)],
        capture_output=True,
        text=True,
        timeout=120,
    )
    other_output = _coqc_text(other_result)
    assert [
        name
        for name, _ in parse_lambda_binders(
            other_output, "IndependentRelationContract.relation_preserve"
        )
    ] == ["A", "relation", "predicate", "other_preserves", "x", "y"]


@pytest.mark.skipif(not HAS_COQ_LSP, reason="real coq-lsp and coqtop are required")
def test_real_nested_section_closure_and_independent_module(tmp_path):
    main_path = tmp_path / "test_section_closure.v"
    other_path = tmp_path / "test_section_closure_other.v"
    shutil.copy(RESOURCE_DIR / "test_section_closure.v", main_path)
    shutil.copy(RESOURCE_DIR / "test_section_closure_other.v", other_path)

    proof_file = ProofFile(str(main_path), timeout=120)
    try:
        inspector = SectionContractInspector(proof_file)
        comparison = inspector.compare_closure(
            ["relation_preserve", "relation_preserve_with_extra"],
            "InnerRelation",
        )
        primary, extra = comparison
        assert primary.before_close.state == "section-open"
        assert primary.before_close.callable_names == [
            "x",
            "y",
            "edge",
            "h_predicate",
        ]
        assert "inner_preserves" in [
            argument.name
            for argument in primary.before_close.pending_section_arguments
        ]
        goal_summary = primary.before_close.goal_summary()
        assert goal_summary is not None
        assert "predicate y" in goal_summary["goals"][0]["ty"]

        assert primary.closed.state == "section-closed"
        assert primary.replayed.state == "section-closed"
        assert primary.closed.callable_names == [
            "inner_preserves",
            "x",
            "y",
            "edge",
            "h_predicate",
        ]
        assert [
            argument.name
            for argument in primary.closed.pending_section_arguments
        ] == ["A", "relation", "predicate"]
        pending_a = primary.closed.pending_section_arguments[0]
        assert pending_a.kind == "section-variable"
        assert pending_a.scope == "RelationClosureExercise"
        inner = primary.closed.argument("inner_preserves")
        assert inner.kind == "section-hypothesis"
        assert inner.scope == "RelationClosureExercise.InnerRelation"

        delta = compare_contracts(primary.closed, extra.closed)
        assert delta.added_arguments == ["inner_extra_fact"]

        proof_file.run()
        outer = proof_file.section_contract("outer_relation_preserve")
        inner_contract = proof_file.section_contract("relation_preserve")
        assert inner_contract.state == "all-sections-closed"
        assert inner_contract.callable_names == [
            "A",
            "relation",
            "predicate",
            "inner_preserves",
            "x",
            "y",
            "edge",
            "h_predicate",
        ]
        assert check_contract_arguments(
            inner_contract, EXTERNAL_CONDITIONS, aliases=ALIASES
        ).compatible
        extra_final = proof_file.section_contract("relation_preserve_with_extra")
        extra_check = check_contract_arguments(
            extra_final, EXTERNAL_CONDITIONS, aliases=ALIASES
        )
        assert not extra_check.compatible
        assert extra_check.missing_arguments == ["inner_extra_fact"]
        assert outer.state == "all-sections-closed"
        assert outer.argument("edge").type == "A -> A -> Prop"
        assert outer.argument("edge").scope == "RelationClosureExercise"
        assert inner_contract.argument("edge").type == "relation x y"
        assert (
            outer.argument("edge").identity
            != inner_contract.argument("edge").identity
        )

        frames = {frame.name: frame for frame in proof_file.context.section_frames}
        external_frame = frames["ExternalUse"]
        external_a = next(
            declaration
            for declaration in external_frame.declarations
            if declaration.name == "A"
        )
        assert inner_contract.argument("A").scope == "RelationClosureExercise"
        assert inner_contract.argument("A").identity != external_a.identity

        bookkeeping = inspector.bookkeeping()
        # compare_closure issues one coalesced Print+Check batch per navigation
        # state (closed, before-close, replayed): 3 batches x 2 names x 2 queries.
        assert bookkeeping["query_batches"] == 3
        assert bookkeeping["query_commands"] == 12
        assert bookkeeping["section_declarations"] >= 8
    finally:
        proof_file.close()

    other_file = ProofFile(str(other_path), timeout=120)
    try:
        other_file.run()
        other = other_file.section_contract("relation_preserve")
        assert other.callable_names == [
            "A",
            "relation",
            "predicate",
            "other_preserves",
            "x",
            "y",
        ]
        assert other.argument("other_preserves").scope == (
            "IndependentRelationContract.OtherRelation"
        )
        assert other.argument("relation").identity != other.argument("A").identity
    finally:
        other_file.close()
