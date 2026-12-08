from coq_stepwatch.stats import StepStats
from coq_stepwatch.model import StepStatus


def _stats(walls):
    from coq_stepwatch.stats import _summarize
    from coq_stepwatch.model import StepRecord, StepKind

    peers = []
    for idx, wall in enumerate(walls):
        record = StepRecord(
            index=idx,
            text="Lemma demo : True.",
            kind=StepKind.LEMMA,
            line=1,
            char_start=0,
            char_end=18,
            status=StepStatus.MEASURED,
            wall_s=wall,
            peak_ws_mb=42.0,
        )
        peers.append(record)
    return _summarize(peers)


def test_median_and_spread_are_reported():
    stats = _stats([0.10, 0.12, 0.11, 0.50, 0.13])
    assert stats.wall_median_s == 0.12
    assert stats.wall_min_s == 0.10
    assert stats.wall_max_s == 0.50
    assert stats.iqr_s is not None and stats.iqr_s >= 0
    assert stats.runs == 5


def test_missing_step_has_no_timing():
    stats = StepStats(
        key="Lemma x : True.",
        declaration="Lemma x : True.",
        line=2,
        status=StepStatus.MISSING,
        runs=5,
        wall_median_s=None,
        wall_min_s=None,
        wall_max_s=None,
        iqr_s=None,
        cv=None,
        peak_ws_mb=None,
    )
    assert stats.status is StepStatus.MISSING
    assert stats.wall_median_s is None
