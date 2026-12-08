from coq_stepwatch.model import StepKind
from coq_stepwatch.splitter import split_sentences


def test_splits_on_top_level_period_only():
    source = (
        'Require Import List.\n'
        'Lemma demo (n : nat) : (n + 0) = n.\n'
        'Proof.\n'
        '  (* comment with a dot. inside *)\n'
        '  reflexivity.\n'
        'Qed.\n'
    )
    sentences = split_sentences(source)
    assert [s.kind for s in sentences] == [
        StepKind.REQUIRE,
        StepKind.LEMMA,
        StepKind.PROOF,
        StepKind.TACTIC,
        StepKind.QED,
    ]
    assert source[sentences[0].char_start:sentences[0].char_end] == "Require Import List."
    assert source[sentences[-1].char_start:sentences[-1].char_end] == "Qed."


def test_dots_in_strings_and_braces_do_not_split():
    source = 'Definition msg := "a.b".\nLemma brace : True.\nProof.\n{ easy. }\nQed.\n'
    sentences = split_sentences(source)
    assert sentences[0].kind is StepKind.DEFINITION
    assert '"a.b".' in sentences[0].text
    brace = next(s for s in sentences if s.text.strip().startswith("{"))
    assert brace.kind is StepKind.TACTIC


def test_unterminated_tail_is_kept():
    source = "Lemma open_goal : True.\nProof.\n  exact I.\n"
    sentences = split_sentences(source)
    assert sentences[-1].text.strip() == "exact I."
    assert len(sentences) == 3


def test_nested_comments_are_balanced():
    source = "(* outer (* inner. *) still. *)\nCheck nat.\n"
    sentences = split_sentences(source)
    assert len(sentences) == 1
    assert sentences[0].text.strip() == "Check nat."
