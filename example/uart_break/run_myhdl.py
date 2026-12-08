import json
import sys
from pathlib import Path

import myhdl
from myhdl import ResetSignal, Signal, StopSimulation, always, block, delay, instance, intbv

from uart_break_tx import uart_break_tx
from wave_check import BREAK_BITS, analyze_waveform, check_scenario, write_json_report


HERE = Path(__file__).resolve().parent
BUILD = HERE / "build"
VCD_PATH = BUILD / "myhdl_uart_break.vcd"

CLK_HALF_TIME = 10


def write_byte_pulse(clk, tx_byte, tx_valid, value):
    yield clk.negedge
    tx_byte.next = value
    tx_valid.next = 1
    yield clk.posedge
    yield clk.negedge
    tx_valid.next = 0


@block
def demo_tb():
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

    @always(delay(CLK_HALF_TIME))
    def clock_generator():
        clk.next = not clk

    @instance
    def stimulus():
        reset_n.next = 0
        yield delay(120)
        reset_n.next = 1
        yield delay(80)

        yield write_byte_pulse(clk, tx_byte, tx_valid, 0xB5)
        yield write_byte_pulse(clk, tx_byte, tx_valid, 0x4A)
        yield delay(500)

        yield write_byte_pulse(clk, tx_byte, tx_valid, 0x5A)
        yield write_byte_pulse(clk, tx_byte, tx_valid, 0xC3)

        yield delay(60)
        break_req.next = 1
        yield break_accepted.posedge
        yield clk.negedge
        break_req.next = 0

        yield break_active.posedge
        yield clk.negedge
        tx_byte.next = 0x9C
        tx_valid.next = 1

        yield delay(100)
        break_req.next = 1
        yield break_rejected.posedge
        yield clk.negedge
        break_req.next = 0

        yield byte_accepted.posedge
        yield clk.negedge
        tx_valid.next = 0

        yield delay(500)
        raise StopSimulation

    return clock_generator, stimulus, dut


def main():
    BUILD.mkdir(parents=True, exist_ok=True)
    myhdl.traceSignals.directory = str(BUILD)
    myhdl.traceSignals.filename = "myhdl_uart_break"
    myhdl.traceSignals.tracebackup = False

    testbench = demo_tb()
    testbench.config_sim(trace=True)
    testbench.run_sim(quiet=1)

    result = analyze_waveform(str(VCD_PATH), "MyHDL")
    errors = check_scenario(result)
    write_json_report([result], BUILD / "myhdl_events.json")

    print("MyHDL decoded frames:", [(frame["start"], frame["byte"]) for frame in result["frames"]])
    print("MyHDL breaks:", result["breaks"])
    print("MyHDL accept pulses:", result["status"]["break_accepted"]["pulses"])
    print("MyHDL reject pulses:", result["status"]["break_rejected"]["pulses"])
    print("MyHDL reject count:", result["reject_count_changes"])
    if errors:
        print("MyHDL CHECK FAILED:")
        for error in errors:
            print(" -", error)
        return 1
    print("MyHDL waveform checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
