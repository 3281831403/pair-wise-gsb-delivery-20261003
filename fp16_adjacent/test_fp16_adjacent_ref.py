import pytest

from fp16_adjacent_ref import (
    DIR_DOWN,
    DIR_UP,
    STATUS_AT_END,
    STATUS_OK,
    STATUS_UNORDERED,
    adjacent,
    edge_cases,
    ordered_codes,
    self_test,
)


def test_edge_cases():
    cases = edge_cases()
    assert len(cases) >= 18


def test_zero_crossing_and_boundaries():
    assert adjacent(0x0000, DIR_UP) == (0x0001, STATUS_OK)
    assert adjacent(0x0000, DIR_DOWN) == (0x8000, STATUS_OK)
    assert adjacent(0x8000, DIR_UP) == (0x0000, STATUS_OK)
    assert adjacent(0x8000, DIR_DOWN) == (0x8001, STATUS_OK)

    assert adjacent(0x03FF, DIR_UP) == (0x0400, STATUS_OK)
    assert adjacent(0x0400, DIR_DOWN) == (0x03FF, STATUS_OK)
    assert adjacent(0x8400, DIR_UP) == (0x83FF, STATUS_OK)
    assert adjacent(0x83FF, DIR_DOWN) == (0x8400, STATUS_OK)

    assert adjacent(0x7BFF, DIR_UP) == (0x7C00, STATUS_OK)
    assert adjacent(0x7C00, DIR_DOWN) == (0x7BFF, STATUS_OK)
    assert adjacent(0xFBFF, DIR_DOWN) == (0xFC00, STATUS_OK)
    assert adjacent(0xFC00, DIR_UP) == (0xFBFF, STATUS_OK)


def test_infinity_endpoints_hold_payload():
    assert adjacent(0x7C00, DIR_UP) == (0x7C00, STATUS_AT_END)
    assert adjacent(0xFC00, DIR_DOWN) == (0xFC00, STATUS_AT_END)
    assert adjacent(0x7C00, DIR_DOWN)[1] == STATUS_OK
    assert adjacent(0xFC00, DIR_UP)[1] == STATUS_OK


@pytest.mark.parametrize("code", [0x7C01, 0x7FFF, 0xFC01, 0xFFFF])
@pytest.mark.parametrize("direction", [DIR_DOWN, DIR_UP])
def test_nan_preserved_and_unordered(code, direction):
    assert adjacent(code, direction) == (code, STATUS_UNORDERED)


def test_rank_sequence_is_contiguous_and_reversible():
    sequence = ordered_codes()
    assert len(sequence) == 63_490
    assert sequence[0] == 0xFC00
    assert sequence[-1] == 0x7C00
    assert sequence[sequence.index(0x8000) + 1] == 0x0000

    for index, code in enumerate(sequence[:-1]):
        nxt, status = adjacent(code, DIR_UP)
        assert status == STATUS_OK
        assert nxt == sequence[index + 1]
        back, back_status = adjacent(nxt, DIR_DOWN)
        assert back_status == STATUS_OK
        assert back == code


def test_full_exhaustive_golden_self_test():
    self_test()
