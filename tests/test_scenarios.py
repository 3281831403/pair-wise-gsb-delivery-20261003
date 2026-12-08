from coqexercise.classify import ExerciseRunner, Label, load_scenario
from coqexercise.coqparse import parse_goals


def _run(exercise_root, coq_session, filename):
    spec = load_scenario(exercise_root / "exercises" / "scenarios" / filename)
    report = ExerciseRunner(coq_session).run(spec)
    return spec, report


def test_nonempty_list_scenario_classifies_every_step(exercise_root, coq_session):
    _, report = _run(exercise_root, coq_session, "nonempty_list.json")
    assert report.passed, [c for c in report.checks if not c["ok"]]
    assert report.prelude_ok and report.setup_ok
    assert all(item.ok for item in report.conclude)
    assert report.session_restarts == 0

    by_id = {step.id: step for step in report.steps}

    noop = by_id["noop_simpl_trap"]
    assert noop.label == Label.CHECK.value
    assert noop.coq_accepted is True
    assert noop.state_changed is False

    bad = by_id["bad_check_with_temp_aux"]
    assert bad.label == Label.EXPECTED_FAILURE.value
    assert bad.coq_accepted is False
    assert bad.rollback_verified is True
    assert bad.rollback_undone >= 1
    assert len(bad.hypothesis_checks) == 1
    hc = bad.hypothesis_checks[0]
    assert hc.name == "temp_nonempty_decomp"
    # The trial auxiliary lemma really appeared after the group...
    assert hc.present_immediately_after is True
    # ...and the verified rollback removed it from the visible context.
    assert hc.absent_after_rollback is True
    restored = parse_goals(bad.goals_after["raw"])
    assert not restored.contains_hypothesis("temp_nonempty_decomp")
    assert parse_goals(bad.goals_before["raw"]).equals(restored)

    intro = by_id["introduce_real_evidence"]
    assert intro.label == Label.PROGRESS.value
    assert intro.state_changed is True
    assert intro.goals_after_raw["goal_count"] == 2

    assert by_id["close_nil_branch"].label == Label.PROGRESS.value
    simpl = by_id["simpl_cons_goal"]
    assert simpl.label == Label.PROGRESS.value
    assert simpl.state_changed is True
    assert "S (" in simpl.goals_after_raw["raw"]


def test_surprise_success_is_rejected_and_goal_restored(exercise_root, coq_session):
    _, report = _run(exercise_root, coq_session, "surprise_check.json")
    assert report.passed, [c for c in report.checks if not c["ok"]]
    assert all(item.ok for item in report.conclude)

    step = report.steps[0]
    assert step.id == "surprise_apply_cons_length"
    assert step.label == Label.UNEXPECTED_SUCCESS.value
    assert step.rejected is True
    assert step.coq_accepted is True
    assert step.state_changed is True
    assert step.rollback_verified is True
    assert step.rollback_undone >= 1

    before = parse_goals(step.goals_before["raw"])
    raw_after = parse_goals(step.goals_after_raw["raw"])
    restored = parse_goals(step.goals_after["raw"])
    # The unexpected success really advanced the proof (no goals)...
    assert raw_after.goal_count == 0
    # ...but the rejected check left the original goal unchanged after rollback.
    assert before.equals(restored)
    assert "a : nat" in restored.raw and "rest : list nat" in restored.raw


def test_repeated_queries_share_one_session_and_control_latency(coq_session):
    runner = ExerciseRunner(coq_session)
    stats = runner.latency_probe(queries=8, command="Check 1.")
    assert stats.queries == 8
    assert stats.same_pid is True
    assert stats.pid == coq_session.pid
    assert stats.session_restarts == 0
    # Local Coq short queries stay well below a generous budget.
    assert stats.median_ms < 2000
    assert stats.max_ms < 5000


def test_ordinary_failure_and_check_labels(exercise_root, coq_session):
    _, report = _run(exercise_root, coq_session, "ordinary_failure.json")
    assert report.passed, [c for c in report.checks if not c["ok"]]
    assert all(item.ok for item in report.conclude)
    by_id = {step.id: step for step in report.steps}

    check_step = by_id["read_only_check"]
    assert check_step.label == Label.CHECK.value
    assert check_step.coq_accepted is True
    assert check_step.state_changed is False

    failure_step = by_id["unmarked_bad_apply"]
    assert failure_step.label == Label.FAILURE.value
    assert failure_step.coq_accepted is False
    assert failure_step.error_lines
    # The failed tactic is atomic: the goal stays n = n.
    assert parse_goals(failure_step.goals_before["raw"]).equals(
        parse_goals(failure_step.goals_after["raw"])
    )
