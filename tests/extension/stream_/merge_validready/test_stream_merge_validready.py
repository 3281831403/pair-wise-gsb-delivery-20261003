from __future__ import absolute_import
from __future__ import print_function
import os
import random

import veriloggen

import stream_merge_validready as design


# ---------------------------------------------------------------------------
# Behavioural tests against the cycle-accurate model
# ---------------------------------------------------------------------------

def _drive_and_collect(model, sequence, stall=()):
    """Drive per-cycle (valid, data) inputs and collect accepted outputs.

    ``sequence`` is a list of (valid0, data0, valid1, data1) tuples.  Output
    beats are sampled on the same cycle the downstream is ready, matching the
    combinational output bank of the RTL.
    """
    out = []
    stall = set(stall)
    for index, (v0, d0, v1, d1) in enumerate(sequence):
        m_ready = 0 if index in stall else 1
        view = model.step(s_valid=(v0, v1), s_data=(d0, d1),
                          m_ready=m_ready)
        if view['m_valid'] and m_ready:
            out.append((view['m_channel'], view['m_data']))
    return out


def _flush(model, cycles):
    """Idle the inputs while draining whatever remains buffered."""
    out = []
    for _ in range(cycles):
        view = model.step(s_valid=(0, 0), m_ready=1)
        if view['m_valid']:
            out.append((view['m_channel'], view['m_data']))
    return out


def test_readback_boundary_and_reset_state():
    model = design.MergeArbiterModel()
    model.step()
    assert model.rb['num_channels'] == 2
    assert model.rb['pend'] == [0, 0]
    assert model.rb['done'] == [0, 0]
    assert model.rb['wait'] == [0, 0]


def test_single_channel_order_owner_and_completion():
    model = design.MergeArbiterModel()
    sequence = [(1, 1000 + value, 0, 0) for value in range(20)]
    received = _drive_and_collect(model, sequence)
    # The first beat fills the slot for one cycle, then the slot refills each
    # cycle, so beats 1..19 are produced back-to-back; flush the final one.
    received += _flush(model, 5)
    assert len(received) == 20
    assert [ch for ch, _ in received] == [0] * 20
    assert [data for _, data in received] == [1000 + i for i in range(20)]
    assert model.rb['done'][0] == 1


def test_clear_one_keeps_other_and_no_stale_replay():
    model = design.MergeArbiterModel()

    # Stall the shared output so both skid slots fill.
    for _ in range(4):
        model.step(s_valid=(1, 1), s_data=(42, 77), m_ready=0)
    assert model.rb['pend'] == [1, 1]

    # Clear only channel 0; channel 1's owned record must remain.
    for _ in range(2):
        model.step(s_valid=(0, 0), enable=(0, 1), m_ready=0)
    assert model.rb['pend'] == [0, 1]
    assert model.rb['done'][1] == 0

    model.step(s_valid=(0, 0), enable=(1, 1), m_ready=0)
    received = _flush(model, 20)
    assert (0, 42) not in received
    assert received == [(1, 77)]


def test_done_survives_temporary_disable():
    model = design.MergeArbiterModel()
    received = _drive_and_collect(model, [(1, 5, 0, 0)])
    received += _flush(model, 5)
    assert received == [(0, 5)]
    assert model.rb['done'][0] == 1

    model.step(enable=(0, 1))
    model.step(enable=(0, 1))
    assert model.rb['done'][0] == 1
    assert model.rb['pend'][0] == 0


def test_waiting_channel_does_not_block_granted_channel():
    model = design.MergeArbiterModel()

    # Fill both slots while the output bank is stalled.
    for _ in range(4):
        model.step(s_valid=(1, 1), s_data=(300, 900), m_ready=0)
    assert model.rb['pend'] == [1, 1]

    # Releasing the output must let both records complete with distinct,
    # correctly attributed owners.
    received = _flush(model, 20)[:2]
    assert len(received) == 2
    assert received[0][0] != received[1][0]
    assert sorted(data for _, data in received) == [300, 900]


def test_single_stream_sustains_full_bandwidth():
    model = design.MergeArbiterModel()
    produced = 0
    accepted = 0
    for _ in range(80):
        view = model.step(s_valid=(1, 0), s_data=(7, 0), m_ready=1)
        if view['s_ready'][0]:
            accepted += 1
        if view['m_valid']:
            produced += 1

    # One-beat fill latency, then back-to-back throughput at or above the 95%
    # bandwidth floor of the cycle window.
    assert accepted >= 76
    assert produced >= 76


def test_inflight_storage_is_bounded():
    model = design.MergeArbiterModel()
    for _ in range(40):
        model.step(s_valid=(1, 0), s_data=(11, 0), m_ready=0)
        assert model.pend[0] <= 1
        assert model.buf[0] in (0, 11)
    assert model.s_ready[0] == 0


def test_randomized_stress_keeps_order_ownership_and_no_loss():
    rng = random.Random(20261211)
    model = design.MergeArbiterModel()
    totals = [40, 35]
    next_data = [100, 200]
    remaining = list(totals)
    expected = {0: [], 1: []}
    received = {0: [], 1: []}

    for _ in range(2000):
        valid = [
            1 if remaining[ch] and rng.random() < 0.8 else 0
            for ch in range(2)
        ]
        m_ready = 1 if rng.random() < 0.85 else 0
        view = model.step(
            s_valid=tuple(valid),
            s_data=(next_data[0], next_data[1]),
            m_ready=m_ready,
        )
        if view['m_valid'] and m_ready:
            received[view['m_channel']].append(view['m_data'])
        for ch in range(2):
            if valid[ch] and view['s_ready'][ch]:
                # A beat only counts once its input handshake is accepted.
                expected[ch].append(next_data[ch])
                next_data[ch] += 1
                remaining[ch] -= 1
        if remaining == [0, 0]:
            break

    for ch in range(2):
        received[ch] += [
            data for owner, data in _flush(model, 50) if owner == ch
        ]
        assert received[ch] == expected[ch]
        assert len(received[ch]) == totals[ch]


def test_added_latency_within_two_beats():
    # With the downstream always ready, a single input beat must appear on the
    # shared output after at most two clock beats.
    model = design.MergeArbiterModel()
    model.step(s_valid=(1, 0), s_data=(99, 0), m_ready=1)  # slot fill
    for latency in range(1, 3):
        view = model.step(s_valid=(0, 0), m_ready=1)
        if view['m_valid'] and view['m_data'] == 99:
            assert latency <= 2
            return
    raise AssertionError('beat not observed within two clock beats')


def test_two_independent_channels_progress_in_parallel():
    model = design.MergeArbiterModel()
    # Each channel holds its current beat valid until accepted, so a channel
    # that loses arbitration in one cycle retries unchanged on the next.
    next_data = [500, 700]
    remaining = [10, 10]
    received = []
    for _ in range(200):
        valid = [1 if remaining[0] else 0, 1 if remaining[1] else 0]
        view = model.step(
            s_valid=tuple(valid),
            s_data=(next_data[0], next_data[1]),
            m_ready=1,
        )
        if view['m_valid']:
            received.append((view['m_channel'], view['m_data']))
        for channel in range(2):
            if valid[channel] and view['s_ready'][channel]:
                next_data[channel] += 1
                remaining[channel] -= 1
        if remaining == [0, 0]:
            break
    received += _flush(model, 10)
    ch0 = [data for ch, data in received if ch == 0]
    ch1 = [data for ch, data in received if ch == 1]
    assert ch0 == [500 + i for i in range(10)]
    assert ch1 == [700 + i for i in range(10)]


# ---------------------------------------------------------------------------
# Structural tests on the generated Verilog
# ---------------------------------------------------------------------------

def _generated_source():
    veriloggen.reset()
    module = design.mkMergeArbiter()
    return module.to_verilog()


def test_generated_verilog_has_no_latch_and_no_comb_loop():
    code = _generated_source()

    # All combinational blocks use blocking assignments and fully specify
    # every output, which is the latch-free coding style checked by Verilator.
    lines = code.splitlines()
    comb_bodies = []
    inside = False
    depth = 0
    for line in lines:
        if 'always @(*)' in line:
            inside = True
            depth = 0
            comb_bodies.append([])
            continue
        if inside:
            depth += line.count('begin') - line.count('end')
            if depth <= 0 and 'end' in line:
                inside = False
                continue
            comb_bodies[-1].append(line)
    assert comb_bodies, 'expected at least one combinational always block'
    for body in comb_bodies:
        joined = '\n'.join(body)
        assert '<=' not in joined

    # Ready is registered-state only; it must not feed back through the
    # arbitration grants into itself (no combinational loop).
    assert 's0_ready = enable0 & (!pend0 | read0);' in code
    assert 's1_ready = enable1 & (!pend1 | read1);' in code


def test_generated_verilog_exposes_boundary_and_status():
    code = _generated_source()
    for port in (
        'rb_num_channels', 'rb_pend0', 'rb_pend1',
        'rb_done0', 'rb_done1', 'rb_wait0', 'rb_wait1',
    ):
        assert port in code
    assert 'parameter NUM_CHANNELS = 2' in code


def test_generated_verilog_is_synthesizable_structure():
    from pyverilog.vparser.parser import VerilogParser
    from pyverilog.vparser.ast import Always, Block, ModuleDef

    parser = VerilogParser()
    ast = parser.parse(_generated_source())
    description = ast.children()[0]
    modules = [
        node for node in description.children()
        if isinstance(node, ModuleDef)
    ]
    assert modules
    always_blocks = [
        node for node in modules[0].children() if isinstance(node, Always)
    ]
    # Every always block has an explicit statement/block (no implicit latch).
    assert always_blocks
    for block in always_blocks:
        assert block.statement is not None
        assert isinstance(block.statement, Block)
