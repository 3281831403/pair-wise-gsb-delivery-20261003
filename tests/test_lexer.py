from coqexercise.lexer import scan_source, scan_file


def test_nested_comments_are_masked():
    source = scan_source(
        "(* outer (* nested *) still comment *)\n"
        "Check 1.\n"
    )
    assert len(source.sentences) == 1
    assert source.sentences[0].text.rstrip().endswith("Check 1.")
    assert "outer" not in source.masked and "nested" not in source.masked
    comment_spans = [span for span in source.spans if span.kind == "comment"]
    assert len(comment_spans) == 1
    assert "nested" in comment_spans[0].text
    # The dot inside the comment must not split sentences.
    assert source.masked.count(".") == 1


def test_string_literal_dot_is_not_terminator():
    source = scan_source('Definition x : string := "a.b.c".\n')
    assert len(source.sentences) == 1
    assert source.sentences[0].text.startswith("Definition x")
    string_spans = [span for span in source.spans if span.kind == "string"]
    assert len(string_spans) == 1
    assert string_spans[0].text == '"a.b.c"'


def test_qualified_name_dot_is_not_sentence_end():
    source = scan_source("Require Import List.\nCheck List.length.\n")
    assert [s.text for s in source.sentences] == [
        "Require Import List.",
        "Check List.length.",
    ]


def test_mentions_inside_comment_and_string_are_flagged():
    source = scan_source(
        '(* apply bad_step. *)\n'
        'Definition note : string := "apply bad_step.".\n'
        'Check 1.\n'
    )
    kinds = {m.kind for m in source.mentions if m.text == "apply bad_step."}
    assert kinds == {"comment", "string"}
    occurrences = source.occurrence_kinds("apply bad_step.")
    assert {kind for _, kind, _ in occurrences} == {"comment", "string"}
    assert not source.has_executable_command("apply bad_step.")


def test_exercise_files_distinguish_teaching_commands(exercise_root):
    nonempty = scan_file(exercise_root / "exercises" / "nonempty_list.v")
    # The deliberately bad inference exists only in the comment block and the
    # string constant; the executable proof uses destruct + lia.
    bad_occurrences = nonempty.occurrence_kinds("apply temp_nonempty_decomp.")
    assert bad_occurrences, "expected the bad check text to be present"
    assert all(kind in ("comment", "string") for _, kind, _ in bad_occurrences)
    assert not nonempty.has_executable_command("temp_nonempty_decomp")
    assert any(m.kind == "string" and "temp_nonempty_decomp" in m.text
               for m in nonempty.mentions)

    surprise = scan_file(exercise_root / "exercises" / "surprise_check.v")
    probe = surprise.occurrence_kinds("apply cons_length_pos.")
    kinds = {kind for _, kind, _ in probe}
    # The same command is a comment mention, a string payload, AND the real
    # correct proof step in the compilable file.
    assert "comment" in kinds and "string" in kinds and "code" in kinds
    assert surprise.has_executable_command("apply cons_length_pos.")


def test_scenario_json_files_load(exercise_root):
    import json

    for name in ("nonempty_list.json", "surprise_check.json", "ordinary_failure.json"):
        data = json.loads(
            (exercise_root / "exercises" / "scenarios" / name).read_text(encoding="utf-8")
        )
        assert data["name"]
        assert data["steps"]
