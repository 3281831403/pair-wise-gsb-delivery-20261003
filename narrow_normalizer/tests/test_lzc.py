import pytest
from myhdl import Signal, block, delay, instance, modbv, StopSimulation

from narrow_normalizer import count_leading_zeros, leading_zero_counter


@block
def _lzc_tb(width, values):
    count_bits = max(1, width.bit_length())
    data = Signal(modbv(0)[width:])
    count = Signal(modbv(0)[count_bits:])
    valid = Signal(bool(0))

    dut = leading_zero_counter(data, count, valid)

    @instance
    def stimulus():
        for value in values:
            data.next = value
            yield delay(2)
            assert int(count) == count_leading_zeros(value, width)
            assert int(valid) == (value != 0)
        raise StopSimulation

    return dut, stimulus


@pytest.mark.parametrize("width", [1, 2, 3, 5, 7, 8])
def test_lzc_exhaustive(width):
    values = list(range(1 << width))
    _lzc_tb(width, values).run_sim()


def test_lzc_all_zero_returns_width():
    width = 8
    data = Signal(modbv(0)[width:])
    count = Signal(modbv(0)[width.bit_length():])
    valid = Signal(bool(0))

    @block
    def tb():
        dut = leading_zero_counter(data, count, valid)

        @instance
        def stimulus():
            yield delay(2)
            assert int(count) == width
            assert int(valid) == 0
            raise StopSimulation

        return dut, stimulus

    tb().run_sim()
