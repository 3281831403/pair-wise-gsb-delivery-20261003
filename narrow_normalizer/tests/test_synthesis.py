from pathlib import Path

import pytest

from narrow_normalizer.synth_check import (
    expected_register_count,
    synthesize,
)

BUILD = Path(__file__).resolve().parents[2] / "build" / "synth"


@pytest.mark.parametrize(
    "width,out_width", [(7, 3), (8, 4), (5, 2), (13, 5), (16, 8)]
)
def test_no_latches_and_fixed_register_banks(width, out_width):
    report = synthesize(width, out_width, BUILD)

    assert report["latch_types"] == []
    assert report["dff_bits"] > 0

    # Every pipeline bit is a flip-flop in one of two fixed banks.  The
    # barrel shifter and LZC are combinational, so changing the width (and
    # hence the number of possible shifts) must not add output registers.
    assert report["dff_bits"] == expected_register_count(width, out_width)
    # Shifter logic must be muxes, never shift-amount-specific storage.
    assert report["mux_count"] > 0


def test_register_count_does_not_scale_with_shift_repertoire():
    narrow = synthesize(8, 4, BUILD)
    wide = synthesize(13, 5, BUILD)

    # Both designs keep exactly two output-state banks; the wider design
    # only grows the data/shift register widths, never the bank count.
    assert narrow["latch_types"] == []
    assert wide["latch_types"] == []
    assert narrow["dff_bits"] == expected_register_count(8, 4)
    assert wide["dff_bits"] == expected_register_count(13, 5)
