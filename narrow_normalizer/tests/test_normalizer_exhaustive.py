import pytest

from narrow_normalizer.testing import (
    expected_sequence,
    stream_tb,
)


@pytest.mark.parametrize("width,out_width", [(3, 2), (5, 3), (7, 3), (8, 4)])
def test_exhaustive_continuous(width, out_width):
    values = list(range(1 << width))
    collected = []
    stream_tb(width, out_width, values, {}, collected).run_sim()
    assert collected == expected_sequence(values, width, out_width)


@pytest.mark.parametrize("width,out_width", [(5, 2), (7, 4), (8, 3)])
def test_exhaustive_with_backpressure(width, out_width):
    values = list(range(1 << width))
    collected = []
    # Every third output is held for two read-side cycles.
    schedule = {index: 2 for index in range(2, len(values), 3)}
    stream_tb(width, out_width, values, schedule, collected).run_sim()
    assert collected == expected_sequence(values, width, out_width)
