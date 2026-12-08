from coq_stepwatch.coqc_backend import parse_time_log
from coq_stepwatch.memory import truncate_text
from coq_stepwatch.model import StepStatus


def test_parse_time_log_extracts_offsets_and_timings():
    log = (
        "Chars 0 - 19 [Require~Import~Lia.] 0.37 secs (0.203u,0.046s)\n"
        "Chars 240 - 246 [(vm_compute).] 0.771 secs (0.718u,0.046s)\n"
        "noise line that is not a timing record\n"
    )
    parsed = parse_time_log(log)
    assert set(parsed) == {(0, 19), (240, 246)}
    assert parsed[(240, 246)] == {
        "wall_s": 0.771,
        "user_s": 0.718,
        "system_s": 0.046,
    }


def test_truncate_text_is_strictly_bounded():
    small = truncate_text("x" * 10, limit=32)
    assert small == "x" * 10
    big = truncate_text("y" * 10_000, limit=128)
    assert len(big) <= 128
    assert big.endswith("chars]")


def test_status_members_cover_waiting_measured_failed_missing():
    assert {status.value for status in StepStatus} == {
        "waiting",
        "measured",
        "failed",
        "missing",
    }


def test_goal_snippet_storage_does_not_grow_with_goal_size():
    limit = 80
    stored = [truncate_text("goal " * size, limit) for size in (1, 100, 10_000)]
    assert all(len(item) <= limit for item in stored)
