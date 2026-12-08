import warnings
from pathlib import Path

import pytest

from narrow_normalizer.equiv_runner import assert_equivalent
from narrow_normalizer.narrow_normalizer import narrow_normalizer
from myhdl import ResetSignal, Signal, modbv

warnings.simplefilter("ignore")

BUILD = Path(__file__).resolve().parents[2] / "build" / "equiv"


def _convert(width, out_width):
    shift_bits = max(1, width.bit_length())
    module_name = f"nn_{width}_{out_width}"
    out_dir = BUILD / module_name
    out_dir.mkdir(parents=True, exist_ok=True)
    dut = narrow_normalizer(
        Signal(bool(0)),
        ResetSignal(0, active=1, isasync=False),
        Signal(modbv(0)[width:]),
        Signal(bool(0)),
        Signal(bool(0)),
        Signal(modbv(0)[out_width:]),
        Signal(modbv(0)[shift_bits:]),
        Signal(bool(0)),
        Signal(bool(0)),
        Signal(bool(0)),
        Signal(bool(0)),
        out_width,
    )
    dut.convert(hdl="Verilog", path=str(out_dir), name=module_name)
    return out_dir / f"{module_name}.v", module_name, out_dir


@pytest.mark.parametrize(
    "width,out_width", [(7, 3), (5, 2), (8, 4), (8, 3), (13, 5)]
)
def test_myhdl_matches_verilog_exhaustive(width, out_width):
    verilog_path, module_name, out_dir = _convert(width, out_width)
    values = list(range(1 << width)) if width <= 8 else None
    if values is None:
        values = [
            (0x9E3779B9 * (i + 1)) & ((1 << width) - 1) for i in range(200)
        ]
    assert_equivalent(
        width,
        out_width,
        values,
        {},
        verilog_path,
        module_name,
        out_dir / "sim",
    )


@pytest.mark.parametrize("width,out_width", [(7, 3), (8, 4)])
def test_myhdl_matches_verilog_with_stalls(width, out_width):
    verilog_path, module_name, out_dir = _convert(width, out_width)
    values = list(range(1 << width))
    schedule = {index: 2 for index in range(1, len(values), 3)}
    assert_equivalent(
        width,
        out_width,
        values,
        schedule,
        verilog_path,
        module_name,
        out_dir / "sim_stall",
    )
