#
# This file is part of LiteDRAM.
#
# Copyright (c) 2026 LiteDRAM contributors
# SPDX-License-Identifier: BSD-2-Clause

"""Simulation tests for litedram.frontend.range_guard.RangeGuard.

The tests mirror the required behaviour:

* a transfer starting inside a non-power-of-two mapping but whose tail crosses
  the real end must not be receipted as fully successful;
* an empty status queue is distinguishable from a valid zero-valued result;
* result records stay tied to their item id under arbitrary reader dwell and
  the record store stays a fixed-size register file;
* out-of-range events are observable through tagged records/counters even when
  later write data equals the old memory contents;
* the configured legal range and every reachable range are cross-checked
  against a Python reference model;
* a rejected item does not affect later independent legal accesses;
* zero-data ranges still produce inspectable records;
* fully legal contiguous traffic keeps one beat per cycle and invalid verdicts
  are visible within two cycles;
* the generated Verilog is latch-free and keeps the physical address width.
"""

import random
import shutil
import subprocess

import pytest

from migen import *
from migen.sim import run_simulation

from litedram.frontend.range_guard import (
    RangeGuard,
    RangeMemoryModel,
    LiteDRAMRangeGuard,
    CODE_OK,
    CODE_PARTIAL,
    CODE_REJECTED,
    POLICY_REJECT,
    POLICY_PARTIAL,
    REASON_TAIL_ABOVE,
)

from test.common import timeout_generator, NativePortDriver


STATUS_FIELDS = [
    "id", "code", "reason", "we", "addr", "reach_end", "base", "limit",
    "total", "accepted", "complete", "value",
]


# ---------------------------------------------------------------------------
# Python reference model
# ---------------------------------------------------------------------------

def reference_verdict(base, end, addr, length, stride, policy):
    """Return (code, accepted_beats, reason_mask, reach_end)."""
    reach_end = addr + length * stride
    inside = (addr >= base) and (reach_end <= end)
    overlap = (addr < end) and (reach_end > base)
    accepted = sum(
        1 for k in range(length)
        if (addr + k * stride) < end and (addr + (k + 1) * stride) > base
    )
    reason = 0
    if addr < base:
        reason |= 1
    if reach_end > end:
        reason |= REASON_TAIL_ABOVE
    if inside:
        code, acc = CODE_OK, length
    elif policy == POLICY_PARTIAL and overlap:
        code, acc = CODE_PARTIAL, accepted
    else:
        code, acc = CODE_REJECTED, 0
    return code, acc, reason, reach_end


# ---------------------------------------------------------------------------
# Coroutine drivers
# ---------------------------------------------------------------------------

def issue_request(dut, we, addr, length):
    yield dut.req.valid.eq(1)
    yield dut.req.we.eq(1 if we else 0)
    yield dut.req.addr.eq(addr)
    yield dut.req.length.eq(length)
    yield
    waited = 0
    while (yield dut.req.ready) == 0:
        yield
        waited += 1
        assert waited < 2000, "request ready timeout"
    yield dut.req.valid.eq(0)
    yield dut.req.we.eq(0)
    yield dut.req.addr.eq(0)
    yield dut.req.length.eq(0)


def stream_writes(dut, words, masks=None, gap=0):
    all_be = (1 << (dut.data_width // 8)) - 1
    for index, data in enumerate(words):
        be = all_be if masks is None else masks[index]
        yield dut.wdata.valid.eq(1)
        yield dut.wdata.data.eq(data)
        yield dut.wdata.we.eq(be)
        yield
        waited = 0
        while (yield dut.wdata.ready) == 0:
            yield
            waited += 1
            assert waited < 4000, "write data ready timeout"
        yield dut.wdata.valid.eq(0)
        yield dut.wdata.data.eq(0)
        yield dut.wdata.we.eq(0)
        for _ in range(gap):
            yield


def drain_reads(dut, count, sink):
    yield dut.rdata.ready.eq(1)
    for _ in range(count):
        waited = 0
        while (yield dut.rdata.valid) == 0:
            yield
            waited += 1
            assert waited < 4000, "read data valid timeout"
        sink.append((yield dut.rdata.data))
        yield
    yield dut.rdata.ready.eq(0)


def capture_status(dut):
    record = {}
    for name in STATUS_FIELDS:
        record[name] = yield getattr(dut.status, name)
    return record


def pop_status(dut, dwell=0, wait_complete=False):
    for _ in range(dwell):
        yield
    waited = 0
    while (yield dut.status.valid) == 0:
        yield
        waited += 1
        assert waited < 4000, "status valid timeout"
    if wait_complete:
        waited = 0
        while (yield dut.status.complete) == 0:
            yield
            waited += 1
            assert waited < 4000, "status complete timeout"
    record = yield from capture_status(dut)
    yield dut.status.ready.eq(1)
    yield
    yield dut.status.ready.eq(0)
    yield
    return record


@passive
def delayed_pop(dut, delay_cycles):
    for _ in range(delay_cycles):
        yield
    while (yield dut.status.valid) == 0:
        yield
    yield dut.status.ready.eq(1)
    yield
    yield dut.status.ready.eq(0)
    yield


@passive
def always_ready_sink(dut, log):
    """Always-ready downstream beat sink; logs each accepted beat with cycle."""
    yield dut.mem_cmd.ready.eq(1)
    cycle = 0
    while True:
        if (yield dut.mem_cmd.valid):
            log.append((
                cycle,
                (yield dut.mem_cmd.addr),
                (yield dut.mem_cmd.data),
                (yield dut.mem_cmd.be),
            ))
        yield
        cycle += 1


@passive
def column_memory_sink(dut, stored, col_bits=3):
    """Downstream sink with a reduced column decode.

    Address low ``col_bits`` select a column; beats landing on columns not
    implemented by the modeled memory are accepted but not stored (the
    equivalent of an unselected DRAM column).  The guard's status must remain
    observable regardless of the downstream column selection.
    """
    yield dut.mem_cmd.ready.eq(1)
    while True:
        if (yield dut.mem_cmd.valid):
            address = (yield dut.mem_cmd.addr)
            data = (yield dut.mem_cmd.data)
            enable = (yield dut.mem_cmd.be)
            column = address & ((1 << col_bits) - 1)
            selected = column < (1 << (col_bits - 1))  # only half the columns
            if selected and enable == 0xF:
                stored[address] = data
            stored["events"].append((address, data, enable, selected))
        yield


@passive
def cycle_ticker(holder):
    while True:
        yield
        holder["cycles"] += 1


def run(dut, *generators, timeout=30000):
    run_simulation(dut, list(generators) + [timeout_generator(timeout)])


def make_dut(**kwargs):
    defaults = dict(
        address_width=24,
        data_width=32,
        range_base=0,
        range_size=64,
        address_stride=1,
        max_length=16,
        status_depth=8,
        policy=POLICY_REJECT,
    )
    defaults.update(kwargs)
    return RangeGuard(**defaults)


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

def test_elaboration_preserves_address_width():
    dut = make_dut(address_width=20, data_width=64, range_base=3, range_size=17)
    assert dut.req.addr.nbits == 20
    assert dut.mem_cmd.addr.nbits == 20
    assert dut.status.addr.nbits == 20
    assert dut.range_base.nbits > 20
    assert len(dut.q_id) == dut.status_depth == 8


def test_legal_full_contiguous_traffic_keeps_throughput():
    dut = make_dut(range_base=0, range_size=64, max_length=32)
    sink_log = []
    clock = {"cycles": 0}
    hold = {}
    words = [0x1000 + i for i in range(32)]

    def driver():
        start = clock["cycles"]
        yield from issue_request(dut, we=1, addr=0, length=32)
        yield from stream_writes(dut, words)
        hold["elapsed"] = clock["cycles"] - start
        record = yield from pop_status(dut, wait_complete=True)
        hold["code"] = record["code"]
        hold["accepted"] = record["accepted"]
        hold["items"] = (yield dut.cnt_items)

    run(dut, driver(), always_ready_sink(dut, sink_log), cycle_ticker(clock))

    assert hold["code"] == CODE_OK
    assert hold["accepted"] == 32
    assert hold["items"] == 1
    assert len(sink_log) == 32
    cycles = [entry[0] for entry in sink_log]
    # No guard-inserted bubbles: accepted beats land on consecutive cycles.
    assert all(b - a == 1 for a, b in zip(cycles, cycles[1:])), cycles
    assert hold["elapsed"] <= 32 + 10, hold["elapsed"]
    for index, (cycle, address, data, be) in enumerate(sink_log):
        assert address == index
        assert data == words[index]
        assert be == 0xF


def test_tail_crossing_non_power_of_two_range_is_rejected():
    """Headline: start inside [8,21); words [18,24) cross the arbitrary end."""
    dut = make_dut(range_base=8, range_size=13, max_length=8,
                   status_depth=8, policy=POLICY_REJECT)
    model = RangeMemoryModel(data_width=32, depth=128)
    hold = {}

    def driver():
        yield from issue_request(dut, we=1, addr=18, length=6)
        yield from stream_writes(dut, [0xA0 + i for i in range(6)])
        rec1 = yield from pop_status(dut)
        assert rec1["code"] == CODE_REJECTED
        assert rec1["accepted"] == 0
        assert rec1["addr"] == 18
        assert rec1["total"] == 6
        assert rec1["reach_end"] == 24
        assert rec1["base"] == 8
        assert rec1["limit"] == 21
        assert rec1["reason"] == REASON_TAIL_ABOVE
        hold["rej_after_first"] = (yield dut.cnt_rejected)

        yield from issue_request(dut, we=1, addr=8, length=2)
        yield from stream_writes(dut, [0xB0, 0xB1])
        rec2 = yield from pop_status(dut)
        assert rec2["code"] == CODE_OK
        assert rec2["accepted"] == 2
        assert rec2["id"] == rec1["id"] + 1

        hold["items"] = (yield dut.cnt_items)
        hold["ok"] = (yield dut.cnt_ok)
        hold["rej"] = (yield dut.cnt_rejected)
        hold["count"] = (yield dut.status_count)

    run(dut, driver(), model.handler(dut))

    assert hold["rej_after_first"] == 1
    assert hold["items"] == 2
    assert hold["ok"] == 1
    assert hold["rej"] == 1
    assert hold["count"] == 0
    # The rejected item never reached memory; only the legal pair was written.
    assert model.written == [(8, 0xB0, 0xF), (9, 0xB1, 0xF)]


def test_partial_policy_forwards_only_valid_prefix():
    dut = make_dut(range_base=8, range_size=13, max_length=8,
                   policy=POLICY_PARTIAL)
    model = RangeMemoryModel(data_width=32, depth=128)
    hold = {}

    def driver():
        yield from issue_request(dut, we=1, addr=18, length=6)
        yield from stream_writes(dut, [0xC0 + i for i in range(6)])
        rec = yield from pop_status(dut)
        assert rec["code"] == CODE_PARTIAL
        assert rec["accepted"] == 3  # words 18,19,20 inside [8,21)
        assert rec["reason"] == REASON_TAIL_ABOVE
        hold["partial"] = (yield dut.cnt_partial)

    run(dut, driver(), model.handler(dut))

    assert hold["partial"] == 1
    assert model.written == [
        (18, 0xC0, 0xF),
        (19, 0xC1, 0xF),
        (20, 0xC2, 0xF),
    ]


def test_byte_addressed_partial_word_boundary_masks_lanes():
    """Byte-addressed 64-bit beats; arbitrary byte end cuts the last word."""
    # Legal byte window [0, 44): five full words (40 bytes) + 4 bytes.
    dut = make_dut(address_width=32, data_width=64, range_base=0,
                   range_end=44, address_stride=8, max_length=8,
                   policy=POLICY_PARTIAL)
    model = RangeMemoryModel(data_width=64, depth=64)

    def driver():
        words = [0x1111111111111111 + i for i in range(6)]
        yield from issue_request(dut, we=1, addr=0, length=6)
        yield from stream_writes(dut, words, masks=[0xFF] * 6)
        rec = yield from pop_status(dut)
        assert rec["code"] == CODE_PARTIAL
        assert rec["accepted"] == 6

    run(dut, driver(), model.handler(dut))

    assert len(model.written) == 6
    for index in range(5):
        address, data, be = model.written[index]
        assert address == index * 8
        assert be == 0xFF
    address, data, be = model.written[5]
    assert address == 40
    assert be == 0x0F  # only the low four byte lanes are legal


def test_status_empty_distinct_from_zero_result():
    dut = make_dut(range_base=0, range_size=16, max_length=4)
    model = RangeMemoryModel(data_width=32, depth=32, init={4: 0x00000000})
    read_data = []
    hold = {}

    def driver():
        assert (yield dut.status.valid) == 0
        assert (yield dut.status_empty) == 1
        assert (yield dut.status_count) == 0

        yield from issue_request(dut, we=0, addr=4, length=1)
        yield from drain_reads(dut, 1, read_data)
        rec = yield from pop_status(dut, wait_complete=True)
        assert rec["code"] == CODE_OK
        assert rec["complete"] == 1
        assert rec["value"] == 0
        hold["count_after_pop"] = (yield dut.status_count)

    run(dut, driver(), model.handler(dut))

    assert read_data == [0]
    assert hold["count_after_pop"] == 0


def test_zero_data_write_still_has_inspectable_status():
    dut = make_dut(range_base=0, range_size=16, max_length=4)
    model = RangeMemoryModel(data_width=32, depth=32)

    def driver():
        yield from issue_request(dut, we=1, addr=2, length=2)
        yield from stream_writes(dut, [0x00000000, 0x00000000])
        rec = yield from pop_status(dut, wait_complete=True)
        assert rec["code"] == CODE_OK
        assert rec["accepted"] == 2
        assert rec["complete"] == 1
        assert rec["value"] == 0
        assert (yield dut.status_empty) == 1

    run(dut, driver(), model.handler(dut))
    assert model.written == [(2, 0, 0xF), (3, 0, 0xF)]


def test_unselected_column_range_still_has_inspectable_status():
    """Ranges hitting an unselected downstream column still get a record."""
    dut = make_dut(range_base=0, range_size=64, max_length=4,
                   policy=POLICY_REJECT)
    stored = {"events": []}
    records = []

    def driver():
        # addr=12 -> low 3 column bits = 4; the toy memory implements only
        # columns 0..3, so this is an unselected column.  Data is all zero.
        yield from issue_request(dut, we=1, addr=12, length=1)
        yield from stream_writes(dut, [0x00000000])
        records.append((yield from pop_status(dut, wait_complete=True)))
        # A selected-column legal write afterwards.
        yield from issue_request(dut, we=1, addr=1, length=1)
        yield from stream_writes(dut, [0xCAFE])
        records.append((yield from pop_status(dut, wait_complete=True)))

    run(dut, driver(), column_memory_sink(dut, stored))

    assert records[0]["code"] == CODE_OK
    assert records[0]["addr"] == 12
    assert records[0]["accepted"] == 1
    assert records[0]["complete"] == 1
    assert records[1]["code"] == CODE_OK
    events = stored["events"]
    assert (12, 0, 0xF, False) in events   # accepted at the guard/sink, unselected
    assert (1, 0xCAFE, 0xF, True) in events
    assert 12 not in stored                # unselected column not stored
    assert stored[1] == 0xCAFE


def test_dwell_time_does_not_change_item_association_or_queue_size():
    rng = random.Random(145)
    dut = make_dut(range_base=0, range_size=128, max_length=8,
                   status_depth=8, id_width=8)
    model = RangeMemoryModel(data_width=32, depth=256)
    plan = []
    for item in range(6):
        addr = item * 4
        length = rng.randint(1, 4)
        words = [rng.randrange(1 << 32) for _ in range(length)]
        dwell = rng.randint(0, 40)
        plan.append((addr, length, words, dwell))
    records = []
    hold = {}

    def driver():
        for item, (addr, length, words, dwell) in enumerate(plan):
            yield from issue_request(dut, we=1, addr=addr, length=length)
            yield from stream_writes(dut, words)
            rec = yield from pop_status(dut, dwell=dwell, wait_complete=True)
            records.append(rec)
            assert rec["id"] == item
            assert rec["addr"] == addr
            assert rec["total"] == length
            assert rec["code"] == CODE_OK
        hold["items"] = (yield dut.cnt_items)
        hold["count"] = (yield dut.status_count)

    run(dut, driver(), model.handler(dut))

    assert [record["id"] for record in records] == list(range(6))
    assert len(dut.q_id) == dut.status_depth == 8
    assert hold["items"] == 6
    assert hold["count"] == 0
    expected = []
    for addr, length, words, _ in plan:
        for offset, data in enumerate(words):
            expected.append((addr + offset, data, 0xF))
    assert model.written == expected


def test_same_value_later_write_does_not_hide_prior_oob():
    old_value = 0x12345678
    dut = make_dut(range_base=0, range_size=16, max_length=8,
                   policy=POLICY_REJECT)
    model = RangeMemoryModel(data_width=32, depth=64, init={5: old_value})
    records = []
    hold = {}

    def driver():
        # OOB item [14,20); its data equals the old value at legal word 5.
        yield from issue_request(dut, we=1, addr=14, length=6)
        yield from stream_writes(dut, [old_value] * 6)
        records.append((yield from pop_status(dut)))
        # Later legal write to word 5 with the same value.
        yield from issue_request(dut, we=1, addr=5, length=1)
        yield from stream_writes(dut, [old_value])
        records.append((yield from pop_status(dut)))
        hold["rej"] = (yield dut.cnt_rejected)
        hold["ok"] = (yield dut.cnt_ok)

    run(dut, driver(), model.handler(dut))

    assert records[0]["code"] == CODE_REJECTED
    assert records[0]["addr"] == 14
    assert records[0]["reach_end"] == 20
    assert records[1]["code"] == CODE_OK
    assert model.written == [(5, old_value, 0xF)]
    assert model.mem[5] == old_value
    assert hold["rej"] == 1
    assert hold["ok"] == 1


def test_stale_failure_response_does_not_end_later_legal_access():
    dut = make_dut(range_base=10, range_size=5, max_length=8,
                    status_depth=4, policy=POLICY_REJECT)
    model = RangeMemoryModel(data_width=32, depth=64, ready_random=30)
    order = []

    def driver():
        # OOB item: window [10,15); addr=12 length=4 -> [12,16).
        yield from issue_request(dut, we=1, addr=12, length=4)
        yield from stream_writes(dut, [1, 2, 3, 4], gap=2)
        first = yield from pop_status(dut, dwell=3)
        order.append(("oob", first["code"]))
        assert (yield dut.req.ready) == 1

        for index, addr in enumerate([10, 11, 12, 13, 14]):
            yield from issue_request(dut, we=1, addr=addr, length=1)
            yield from stream_writes(dut, [0x20 + index])
            record = yield from pop_status(dut, dwell=(index % 3))
            order.append(("ok", record["code"]))
            assert record["code"] == CODE_OK

    run(dut, driver(), model.handler(dut))

    assert order[0] == ("oob", CODE_REJECTED)
    assert all(code == CODE_OK for _, code in order[1:])
    assert [address for address, _, _ in model.written] == [10, 11, 12, 13, 14]


def test_invalid_verdict_visible_within_two_cycles():
    dut = make_dut(range_base=0, range_size=8, max_length=4,
                   status_depth=4, policy=POLICY_REJECT)
    model = RangeMemoryModel(data_width=32, depth=32)
    latencies = []

    def driver():
        for addr, length in [(6, 4), (0, 1)]:
            yield dut.req.valid.eq(1)
            yield dut.req.we.eq(1)
            yield dut.req.addr.eq(addr)
            yield dut.req.length.eq(length)
            yield
            while (yield dut.req.ready) == 0:
                yield
            polls = 0
            while (yield dut.status.valid) == 0:
                yield
                polls += 1
            latencies.append(polls)
            record = yield from capture_status(dut)
            assert record["addr"] == addr
            yield dut.status.ready.eq(1)
            yield
            yield dut.status.ready.eq(0)
            yield dut.req.valid.eq(0)
            yield from stream_writes(dut, [0] * length)

    run(dut, driver(), model.handler(dut))

    assert latencies[0] <= 2, latencies


def test_random_ranges_crosscheck_reference_model():
    rng = random.Random(20261211)
    base = rng.randint(0, 4)
    size = rng.randint(1, 40)
    end = base + size
    dut = make_dut(address_width=16, data_width=32, range_base=base,
                   range_end=end, max_length=8, status_depth=32,
                   policy=POLICY_PARTIAL)
    model = RangeMemoryModel(data_width=32, depth=512)
    n_items = 40
    plan = []
    for _ in range(n_items):
        addr = rng.randint(max(0, base - 4), end + rng.randint(0, 6))
        length = rng.randint(1, 8)
        we = rng.randint(0, 1)
        words = [rng.randrange(1 << 32) for _ in range(length)]
        plan.append((addr, length, we, words))
    records = []

    def driver():
        for addr, length, we, words in plan:
            yield from issue_request(dut, we=we, addr=addr, length=length)
            if we:
                yield from stream_writes(dut, words)
            else:
                sink = []
                yield from drain_reads(dut, length, sink)
            records.append((yield from pop_status(dut)))

    run(dut, driver(), model.handler(dut), timeout=60000)

    assert len(records) == n_items
    expected_writes = []
    for (addr, length, we, words), record in zip(plan, records):
        code, acc, reason, reach_end = reference_verdict(
            base, end, addr, length, 1, POLICY_PARTIAL)
        assert record["code"] == code, (base, end, addr, length,
                                        record["code"], code)
        assert record["accepted"] == acc
        assert record["reason"] == reason
        assert record["reach_end"] == reach_end
        assert record["base"] == base
        assert record["limit"] == end
        if we and code in (CODE_OK, CODE_PARTIAL):
            for offset in range(length):
                beat_addr = addr + offset
                if beat_addr < end and beat_addr + 1 > base:
                    expected_writes.append((beat_addr, words[offset], 0xF))

    assert model.written == expected_writes
    # Byte-range cross-check at four bytes per 32-bit word.
    for (addr, length, _, _), record in zip(plan, records):
        assert record["reach_end"] * 4 == (addr + length) * 4
        assert record["base"] * 4 == base * 4
        assert record["limit"] * 4 == end * 4


def test_status_queue_backpressure_when_reader_never_pops():
    dut = make_dut(range_base=0, range_size=128, max_length=2,
                   status_depth=3, policy=POLICY_REJECT)
    model = RangeMemoryModel(data_width=32, depth=64)
    hold = {}

    def driver():
        for index in range(3):
            yield from issue_request(dut, we=1, addr=index, length=1)
            yield from stream_writes(dut, [index])
        hold["count_full"] = (yield dut.status_count)
        # Fourth request blocks until the delayed reader frees one record.
        yield from issue_request(dut, we=1, addr=9, length=1)
        yield from stream_writes(dut, [9])
        hold["items"] = (yield dut.cnt_items)

    run(dut, driver(), model.handler(dut), delayed_pop(dut, 12))

    assert hold["count_full"] == 3
    assert hold["items"] == 4
    assert len(dut.q_code) == 3
    assert model.written == [(0, 0, 0xF), (1, 1, 0xF), (2, 2, 0xF),
                             (9, 9, 0xF)]


def test_verilog_is_latch_free_and_width_preserved(tmp_path):
    """Generate Verilog and check with Yosys that no latch is inferred."""
    from litex.gen.fhdl import verilog

    dut = make_dut(address_width=18, data_width=32, range_base=5,
                   range_size=11, max_length=6, status_depth=4)
    dut.clock_domains.cd_sys = ClockDomain()
    ios = set()
    for record in (dut.req, dut.wdata, dut.rdata, dut.mem_cmd,
                   dut.mem_rdata, dut.status):
        for entry in record.layout:
            ios.add(getattr(record, entry[0]))
    result = verilog.convert(dut, ios=ios, name="RangeGuard",
                             comb_cycle_policy="error")
    source = result.get_main_source() if hasattr(result, "get_main_source") \
        else result.main_source
    verilog_path = tmp_path / "range_guard.v"
    verilog_path.write_text(source, encoding="utf-8")

    assert "[17:0] req_addr" in source
    assert "[17:0] mem_cmd_addr" in source
    assert "[17:0] status_addr" in source

    yosys = shutil.which("yosys")
    if yosys is None:
        pytest.skip("yosys not available")
    script = tmp_path / "check.ys"
    log_path = tmp_path / "yosys.log"
    script.write_text(
        f"read_verilog {verilog_path.as_posix()}\n"
        "synth -top RangeGuard\n"
        "check\n"
        "stat\n",
        encoding="utf-8",
    )
    with open(log_path, "w", encoding="utf-8", errors="replace") as logf:
        proc = subprocess.run([yosys, "-s", str(script)],
                             stdout=logf, stderr=subprocess.STDOUT, timeout=180)
    log_text = log_path.read_text(encoding="utf-8", errors="replace")
    assert proc.returncode == 0, log_text[-4000:]
    # Yosys reports "No latch inferred" for every combinational signal; a real
    # inferred latch would appear as a $_DLATCH_* cell in the stat table.
    assert "$_DLATCH" not in log_text.upper(), log_text[-4000:]
    inferred = [
        line for line in log_text.splitlines()
        if "latch inferred" in line.lower()
        and "no latch inferred" not in line.lower()
    ]
    assert not inferred, inferred


# ---------------------------------------------------------------------------
# LiteDRAM NativePort integration
# ---------------------------------------------------------------------------

@passive
def native_port_memory(port, memory):
    """Combined read/write memory speaking one LiteDRAMNativePort."""
    byte_lanes = port.data_width // 8
    yield port.cmd.ready.eq(0)
    yield port.wdata.ready.eq(0)
    yield port.rdata.valid.eq(0)

    def write_mem(address, data, enable):
        mask = 0
        for lane in range(byte_lanes):
            if enable & (1 << lane):
                mask |= 0xFF << (8 * lane)
        memory[address % len(memory)] = (
            memory[address % len(memory)] & ~mask
        ) | (data & mask)

    while True:
        if (yield port.cmd.valid):
            address = (yield port.cmd.addr) % len(memory)
            is_write = (yield port.cmd.we)
            yield port.cmd.ready.eq(1)
            yield
            yield port.cmd.ready.eq(0)
            if is_write:
                waited = 0
                while (yield port.wdata.valid) == 0:
                    yield
                    waited += 1
                    assert waited < 4000
                yield port.wdata.ready.eq(1)
                data = yield port.wdata.data
                enable = yield port.wdata.we
                yield
                yield port.wdata.ready.eq(0)
                write_mem(address, data, enable)
            else:
                yield port.rdata.valid.eq(1)
                yield port.rdata.data.eq(memory[address])
                yield
                waited = 0
                while (yield port.rdata.ready) == 0:
                    yield
                    waited += 1
                    assert waited < 4000
                yield port.rdata.valid.eq(0)
                yield port.rdata.data.eq(0)
        yield


def test_litedram_native_port_adapter_isolates_oob_and_preserves_width():
    """End-to-end through LiteDRAM NativePortDriver + a NativePort memory."""
    dut = LiteDRAMRangeGuard(
        address_width=16, data_width=32,
        range_base=10, range_size=5,  # legal word window [10, 15)
        status_depth=8, policy=POLICY_REJECT,
    )
    assert dut.upstream.cmd.addr.nbits == 16
    assert dut.downstream.cmd.addr.nbits == 16

    memory = [0] * 64
    driver = NativePortDriver(dut.upstream)
    read_values = []
    status_records = []
    hold = {}

    def producer():
        # OOB write at word 15 (just past end=15): rejected, no memory write.
        yield from driver.write(15, data=0xDEADBEEF, we=0xF)
        status_records.append((yield from pop_status(dut.guard)))
        # Legal writes inside [10,15).
        yield from driver.write(10, data=0x11111111, we=0xF)
        status_records.append((yield from pop_status(dut.guard)))
        yield from driver.write(14, data=0x22222222, we=0xF)
        status_records.append((yield from pop_status(dut.guard)))
        # Legal read returns the stored word.
        read_values.append((yield from driver.read(10)))
        status_records.append((yield from pop_status(dut.guard)))
        # OOB read is deterministically zero-filled and receipted rejected.
        read_values.append((yield from driver.read(15)))
        status_records.append((yield from pop_status(dut.guard)))
        hold["rejected"] = (yield dut.cnt_rejected)
        hold["ok"] = (yield dut.cnt_ok)

    run(dut, producer(), *driver.generators(),
        native_port_memory(dut.downstream, memory), timeout=60000)

    assert memory[10] == 0x11111111
    assert memory[14] == 0x22222222
    assert memory[15] == 0
    assert read_values == [0x11111111, 0]
    assert [record["code"] for record in status_records] == [
        CODE_REJECTED, CODE_OK, CODE_OK, CODE_OK, CODE_REJECTED,
    ]
    assert [record["addr"] for record in status_records] == [15, 10, 14, 10, 15]
    assert [record["id"] for record in status_records] == [0, 1, 2, 3, 4]
    assert hold["rejected"] == 2
    assert hold["ok"] == 3
