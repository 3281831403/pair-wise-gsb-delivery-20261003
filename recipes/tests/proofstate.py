"""Acceptance checks for proof-state snapshots.

To run::

   $ python proofstate.py
       # Real SerAPI + coqc test; prints OK
"""

from pathlib import Path
import os
import shutil
import subprocess
import sys

THIS = Path(__file__).absolute()
sys.path.insert(0, str(THIS.parents[2]))

from alectryon.serapi import annotate_with_states

BAD = r"""Lemma two_subgoals (H : True) : True /\ (True -> True).
Proof.
  split.
  - exact I.
  - exact I.
Qed.
"""

SAME_SHAPE = r"""Lemma same_shape : True -> True.
Proof.
  intros _.
  exact I.
Qed.
"""

GOOD = (THIS.parent / "proofstate.v").read_text(encoding="utf-8")

def conclusions(goals):
    return [goal.conclusion for goal in goals]

def hypotheses(goals):
    return [[(hyp.names, hyp.type) for hyp in goal.hypotheses] for goal in goals]

def find(trace, contents):
    matches = [state for state in trace if state.contents.strip() == contents]
    assert len(matches) == 1, (contents, [state.contents for state in trace])
    return matches[0]

def check_good_trace():
    trace = annotate_with_states([GOOD])
    assert len(trace) == 10, len(trace)

    split = trace.state(2)
    assert conclusions(split.before) == ["True /\\ (True -> True)"]
    assert hypotheses(split.before) == [[(['H'], 'True')]]
    assert conclusions(split.after) == ["True", "True -> True"]

    focus = trace.state(4)
    assert conclusions(focus.before) == ["True", "True -> True"]
    assert conclusions(focus.after) == ["True"]

    close_first = trace.state(5)
    assert conclusions(close_first.before) == ["True"]
    assert close_first.after == []

    show = trace.state(3)
    assert show.before == show.after
    assert show.unchanged, (conclusions(show.before), conclusions(show.after))
    assert hypotheses(show.before) == [[(['H'], 'True')], [(['H'], 'True')]]
    assert any("2 goals" in message.contents for message in show.messages)

    comments = trace.comments()
    expected = ["[split] turns the conjunction into two subgoals.",
                "[Show.] prints the current proof state; it changes no hypotheses.",
                "[exact I] closes the first goal and exposes the second.",
                "[intros _] makes the second conclusion concrete."]
    positions = [next(i for i, comment in enumerate(comments) if text in comment)
                 for text in expected]
    assert positions == sorted(positions), positions
    return trace

def check_selection():
    trace = annotate_with_states([GOOD], select=[2, 3, 8])
    assert trace.selected == (2, 3, 8), trace.selected
    assert set(trace.states) == {2, 3, 8}
    try:
        trace.state(4)
    except KeyError:
        pass
    else:
        raise AssertionError("unselected sentence retained a state")

    # Text fragments and lightweight sentence entries remain in place, but
    # unselected sentences do not carry a full pair of goal objects.
    assert any(comment == " " or "[split]" in comment for comment in trace.comments())
    assert trace.sentence(4).goals == []
    assert len(trace.states) == 3

def check_failure():
    bad = annotate_with_states([BAD])
    # The first exact closes the first goal; select the second one explicitly.
    failed = [state for state in bad
              if state.contents.strip() == "exact I." and state.failed][0]
    assert failed.before == failed.at_error
    assert conclusions(failed.before) == ["True -> True"]
    assert hypotheses(failed.before) == [[(['H'], 'True')]]
    assert failed.after is None
    assert "expected to have type" in failed.error
    assert failed.succeeded is False
    assert failed.messages

    # The next sentence must not inherit a later successful result.  In this
    # document Coq stays blocked after the failure, so Qed is also a failure.
    after_failure = [state for state in bad if state.index > failed.index]
    assert after_failure, "failure did not leave a following sentence"
    assert all(state.after is None for state in after_failure), \
        [(state.index, conclusions(state.after or [])) for state in after_failure]
    assert all(state.failed for state in after_failure)

    same = annotate_with_states([SAME_SHAPE])
    good_exact = find(same, "exact I.")
    assert good_exact.after == []
    assert conclusions(good_exact.before) == ["True"]
    # The failed sentence in the other trace is still a failure; it did not
    # borrow this successful after-state.
    assert failed.after is None
    return failed, good_exact

def check_coqlsp_protocol():
    from alectryon.coqlsp import CoqLSPOutput, ProofGoalsRequest
    from alectryon.core import Position
    req = ProofGoalsRequest(None, "file:///tmp/proof.v",
                            Position("proof.v", 1, 0), "Prev")
    params = req.params
    assert params["mode"] == "Prev"
    assert params["position"] == {"line": 0, "character": 0}
    info = {
        "goals": [{"info": {"name": None}, "ty": "True", "hyps": []}],
        "messages": [],
        "error": {"message": "boom"},
    }
    goals, messages, error = CoqLSPOutput.decode_state(info)
    assert [goal.conclusion for goal in goals] == ["True"]
    assert messages == []
    assert error == "boom"

def check_real_compile(coqc):
    src = GOOD
    assert "Lemma two_subgoals (H : True) : True /\\ (True -> True)." in src
    fpath = THIS.parent / "proofstate.v"
    artifacts = [fpath.with_suffix(suffix) for suffix in
                 (".vo", ".glob", ".vok", ".vos", ".aux")]
    artifacts.append(fpath.with_name("." + fpath.stem + ".aux"))
    try:
        proc = subprocess.run([coqc, str(fpath)], cwd=THIS.parent,
                              capture_output=True, text=True, encoding="utf-8",
                              env=os.environ.copy(), timeout=30)
        assert proc.returncode == 0, proc.stdout + proc.stderr
    finally:
        for artifact in artifacts:
            if artifact.exists():
                artifact.unlink()

def main():
    coqc = shutil.which("coqc")
    sertop = shutil.which("sertop")
    if not coqc or not sertop:
        print("SKIP: coqc or sertop not found")
        return 0
    if "COQLIB" not in os.environ:
        os.environ["COQLIB"] = subprocess.check_output(
            [coqc, "-where"], text=True, encoding="utf-8").strip()
    check_good_trace()
    check_selection()
    check_failure()
    check_coqlsp_protocol()
    check_real_compile(coqc)
    print("OK")
    return 0

if __name__ == "__main__":
    sys.exit(main())
