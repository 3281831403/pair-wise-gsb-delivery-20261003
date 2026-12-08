import sys
from pathlib import Path

from myhdl import ResetSignal, Signal, intbv

HERE = Path(__file__).resolve().parent
BUILD = HERE / "build"
sys.path.insert(0, str(HERE))

from uart_break_tx import uart_break_tx  # noqa: E402
from wave_check import BREAK_BITS  # noqa: E402


def build_verilog():
    BUILD.mkdir(parents=True, exist_ok=True)

    tx = Signal(bool(1))
    clk = Signal(bool(0))
    reset_n = ResetSignal(0, active=0, isasync=True)
    tx_valid = Signal(bool(0))
    tx_byte = Signal(intbv(0)[8:])
    tx_ready = Signal(bool(1))
    break_req = Signal(bool(0))
    break_bits = Signal(intbv(BREAK_BITS)[8:])
    byte_accepted = Signal(bool(0))
    break_accepted = Signal(bool(0))
    break_rejected = Signal(bool(0))
    break_busy = Signal(bool(0))
    break_active = Signal(bool(0))
    break_done = Signal(bool(0))
    break_accept_cycle = Signal(intbv(0)[32:])
    reject_count = Signal(intbv(0)[8:])
    cycle_count = Signal(intbv(0)[32:])
    frame_start = Signal(bool(0))

    dut = uart_break_tx(
        tx,
        clk,
        reset_n,
        tx_valid,
        tx_byte,
        tx_ready,
        break_req,
        break_bits,
        byte_accepted,
        break_accepted,
        break_rejected,
        break_busy,
        break_active,
        break_done,
        break_accept_cycle,
        reject_count,
        cycle_count,
        frame_start,
        bit_cycles=1,
        frame_bit_times=10,
        pre_break_idle_bits=1,
        post_break_idle_bits=1,
    )
    dut.convert(
        hdl="Verilog",
        path=str(BUILD),
        testbench=False,
        trace=False,
    )
    print(BUILD / "uart_break_tx.v")


if __name__ == "__main__":
    build_verilog()
