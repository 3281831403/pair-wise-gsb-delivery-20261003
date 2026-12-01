import json

from diagnostics import finished_registry_observation as diagnostic


def _scenario(report, mode, clock_policy):
    return next(
        scenario
        for scenario in report.scenarios
        if scenario.mode == mode and scenario.clock_policy == clock_policy
    )


def test_fixture_contains_all_four_states():
    report = diagnostic.run_diagnostic(verify_repeat=False)
    scenario = _scenario(report, diagnostic.MODE_READ_ONLY, diagnostic.CLOCK_FIXED)

    assert scenario.initial.zset_ids == diagnostic.FIXTURE_IDS
    assert scenario.initial.hash_exists('expired-index') is True
    assert scenario.initial.hash_exists('boundary-index') is True
    assert scenario.initial.hash_exists('orphan-index') is False
    assert scenario.initial.hash_exists('live-job') is True


def test_read_only_and_single_member_do_not_run_cleanup():
    report = diagnostic.run_diagnostic(verify_repeat=False)

    for mode in (diagnostic.MODE_READ_ONLY, diagnostic.MODE_SINGLE_MEMBER):
        scenario = _scenario(report, mode, diagnostic.CLOCK_FIXED)
        assert scenario.after.zset_ids == diagnostic.FIXTURE_IDS
        assert not any(
            event.operation.startswith('ZREMRANGEBYSCORE') for event in scenario.events
        )

    single = _scenario(report, diagnostic.MODE_SINGLE_MEMBER, diagnostic.CLOCK_FIXED)
    assert all(value == 'present' for _job_id, value in single.read_result)


def test_default_page_cleanup_removes_expired_and_boundary_entries():
    report = diagnostic.run_diagnostic(verify_repeat=False)
    scenario = _scenario(report, diagnostic.MODE_DEFAULT_PAGE, diagnostic.CLOCK_FIXED)

    assert scenario.before.zset_ids == diagnostic.FIXTURE_IDS
    assert scenario.before.score('boundary-index') == diagnostic.BASE_TIMESTAMP
    assert scenario.read_result == ('orphan-index', 'live-job')
    assert scenario.after.zset_ids == ('orphan-index', 'live-job')
    assert diagnostic._cleanup_removed(scenario) == ['expired-index', 'boundary-index']
    assert scenario.after.rank('orphan-index') == 0
    assert scenario.after.rank('live-job') == 1


def test_cleanup_removal_does_not_hide_a_live_job_from_fetch():
    report = diagnostic.run_diagnostic(verify_repeat=False)
    fixed = _scenario(report, diagnostic.MODE_DEFAULT_PAGE, diagnostic.CLOCK_FIXED)
    advanced = _scenario(report, diagnostic.MODE_DEFAULT_PAGE, diagnostic.CLOCK_ADVANCE)

    assert fixed.fetch_result('expired-index').startswith('ok')
    assert fixed.before.hash_exists('expired-index') is True
    assert fixed.after.hash_exists('expired-index') is True

    assert advanced.before.hash_exists('expired-index') is False
    assert advanced.fetch_result('expired-index') == 'NoSuchJobError'


def test_read_event_changes_only_the_boundary_hash():
    report = diagnostic.run_diagnostic(verify_repeat=False)
    scenario = _scenario(report, diagnostic.MODE_DEFAULT_PAGE, diagnostic.CLOCK_FIXED)

    assert scenario.before.hash_exists('boundary-index') is True
    assert scenario.after.hash_exists('boundary-index') is False
    assert diagnostic._hash_change_source(scenario, 'boundary-index') == 'fixture read DEL'
    assert scenario.after.hash_exists('live-job') is True


def test_advancing_clock_expires_hashes_before_cleanup():
    report = diagnostic.run_diagnostic(verify_repeat=False)
    scenario = _scenario(report, diagnostic.MODE_DEFAULT_PAGE, diagnostic.CLOCK_ADVANCE)

    assert scenario.observed_at == diagnostic.BASE_TIMESTAMP + diagnostic.ADVANCE_SECONDS
    assert scenario.before.hash_exists('expired-index') is False
    assert scenario.before.hash_exists('boundary-index') is False
    assert scenario.before.hash_exists('orphan-index') is False
    assert scenario.before.hash_exists('live-job') is True
    assert diagnostic._hash_change_source(scenario, 'expired-index') == 'already expired before query'
    assert scenario.fetch_result('expired-index') == 'NoSuchJobError'


def test_report_is_deterministic_and_json_serializable():
    first = diagnostic.run_diagnostic(verify_repeat=True)
    second = diagnostic.run_diagnostic(verify_repeat=True)

    assert first.repeat_equal is True
    assert first.fingerprint
    assert first.fingerprint == second.fingerprint
    assert diagnostic.render_markdown(first) == diagnostic.render_markdown(second)
    assert json.loads(diagnostic.render_json(first))['scenarios']
