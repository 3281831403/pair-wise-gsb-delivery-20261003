"""Sticky-bit provenance tests.

The sticky flag must be raised exclusively by bits that leave the output
window during truncation.  A set bit landing exactly on the output's
least-significant edge is retained and therefore must not set sticky,
even when every discarded bit happens to be zero.
"""

import pytest

from narrow_normalizer.reference import normalize_narrow
from narrow_normalizer.testing import stream_tb


@pytest.mark.parametrize("width,out_width", [(7, 3), (8, 4), (5, 2)])
def test_edge_bit_set_but_discarded_all_zero(width, out_width):
    edge_position = width - out_width
    edge_only = 1 << edge_position
    edge_and_discarded = edge_only | 1
    values = [edge_only, edge_and_discarded]

    collected = []
    stream_tb(width, out_width, values, {}, collected).run_sim()

    edge_result, mixed_result = collected
    edge_data, edge_shift, edge_sticky, edge_zero = edge_result
    mixed_data, mixed_shift, mixed_sticky, mixed_zero = mixed_result

    # No discarded bit is set, so sticky stays low despite a 1 sitting on
    # the output window's edge (which normalizes to its top bit).
    assert edge_sticky == 0
    assert edge_zero == 0
    assert edge_data == 1 << (out_width - 1)

    # Adding one low-order discarded bit flips only sticky; data and shift
    # stay identical, proving the flag's source segment.
    assert mixed_sticky == 1
    assert mixed_data == edge_data
    assert mixed_shift == edge_shift


def test_reference_model_segments():
    width, out_width = 7, 3
    edge_only = 1 << (width - out_width)
    zero, shift, data, sticky = normalize_narrow(edge_only, width, out_width)
    assert sticky is False
    assert data == 4

    zero, shift, data, sticky = normalize_narrow(
        edge_only | 1, width, out_width
    )
    assert sticky is True
    assert data == 4
