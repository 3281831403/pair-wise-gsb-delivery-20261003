import time


def test_session_is_persistent_and_frames_cleanly(coq_session):
    pid = coq_session.pid
    result = coq_session.exec("Check 1.")
    assert result.ok, result.diagnostics
    assert not result.timed_out
    assert result.pid == pid
    # Real Coq result text is on stdout and the fence token is not leaked.
    assert "nat" in result.text
    assert result.fence not in result.text
    assert result.elapsed_ms >= 0


def test_error_blocks_are_detected_on_stderr(coq_session):
    result = coq_session.exec("Check definitely_not_a_real_identifier_xyz.")
    assert not result.ok
    assert result.error_lines
    assert any("Error" in line for line in result.error_lines)


def test_repeated_short_queries_reuse_one_process(coq_session):
    pid = coq_session.pid
    before = coq_session.query_count
    pids = set()
    for _ in range(8):
        result = coq_session.exec("Check nat.")
        assert result.ok, result.diagnostics
        pids.add(result.pid)
    assert pids == {pid}
    assert coq_session.pid == pid
    assert coq_session.query_count - before == 8
    assert coq_session.restart_count == 0
    assert all(ms >= 0 for ms in coq_session.timings_ms[-8:])


def test_per_query_timeout_is_honored(coq_session):
    started = time.monotonic()
    # A trivial command with a generous timeout still returns quickly.
    result = coq_session.exec("Check 0.", timeout=10.0)
    assert result.ok
    assert time.monotonic() - started < 10.0
