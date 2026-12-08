import pytest

from narrow_normalizer.reference import normalize_narrow
from narrow_normalizer.testing import (
    expected_sequence,
    stream_tb,
)


def acceptance_values(width, out_width):
    """Four mandated sample categories for a given width configuration."""
    edge_bit = 1 << (width - out_width)
    one_beyond = edge_bit | 1
    return {
        "all_zero": 0,
        "lowest_bit_only": 1,
        "fits_output_edge": edge_bit,
        "one_bit_beyond_edge": one_beyond,
    }


@pytest.mark.parametrize("width,out_width", [(7, 3), (5, 2), (8, 4), (16, 4)])
def test_acceptance_samples(width, out_width):
    samples = acceptance_values(width, out_width)
    values = list(samples.values())
    collected = []
    stream_tb(
        width, out_width, values, {}, collected
    ).run_sim()

    expected = expected_sequence(values, width, out_width)
    assert collected == expected

    # Explicit semantic checks for the four mandated categories.
    by_name = dict(zip(samples.keys(), collected))

    data, shift, sticky, zero = by_name["all_zero"]
    assert (zero, data, sticky, shift) == (1, 0, 0, width)

    data, shift, sticky, zero = by_name["lowest_bit_only"]
    assert zero == 0
    assert shift == width - 1
    assert data == (1 << (out_width - 1))

    data, shift, sticky, zero = by_name["fits_output_edge"]
    ref_zero, ref_shift, ref_data, ref_sticky = normalize_narrow(
        samples["fits_output_edge"], width, out_width
    )
    assert (data, shift, sticky, zero) == (
        ref_data,
        ref_shift,
        int(ref_sticky),
        int(ref_zero),
    )
    assert sticky == 0

    data, shift, sticky, zero = by_name["one_bit_beyond_edge"]
    assert sticky == 1
    assert zero == 0
