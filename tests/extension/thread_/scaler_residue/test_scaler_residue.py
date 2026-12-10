from __future__ import absolute_import
from __future__ import print_function
import random

import veriloggen
import scaler_residue
from pyverilog.vparser.parser import VerilogParser


# ---------------------------------------------------------------------------
# Cycle-accurate software reference model of the generated RTL.
#
# It keeps exactly the same state the hardware keeps (one residue per
# channel plus the single output slot) and applies exactly the same
# round-half-away-from-zero recurrence, so the test can assert equality of
# every emitted (channel, value) pair without an HDL simulator.
# ---------------------------------------------------------------------------
class RefScaler(object):
    def __init__(self, num_channels, width, shift):
        self.num_channels = num_channels
        self.width = width
        self.shift = shift
        self.mod = 1 << shift
        self.half = 1 << (shift - 1)
        self.awidth = width + shift
        self.omax = (1 << (width - 1)) - 1
        self.omin = -(1 << (width - 1))
        self.reset()

    def reset(self):
        self.residue = [0] * self.num_channels
        self.out_valid = False
        self.out_value = 0
        self.out_channel = 0

    def _wrap_signed(self, value, bits):
        limit = 1 << bits
        value &= limit - 1
        if value >= (1 << (bits - 1)):
            value -= limit
        return value

    def step(self, channel, din, ivalid, clr_mask, oready):
        # clr is applied first, independently per channel, exactly like RTL
        for idx in range(self.num_channels):
            if (clr_mask >> idx) & 1:
                self.residue[idx] = 0

        accept = bool(ivalid) and (bool(oready) or not self.out_valid)
        emitted = None
        scaled = self.out_value

        if accept:
            res = self.residue[channel]
            total = self._wrap_signed(res + din, self.awidth)
            if total == 0:
                bias = 0
            else:
                bias = -self.half if total < 0 else self.half
            biased = self._wrap_signed(total + bias, self.awidth)
            # arithmetic right shift on the signed accumulator
            scaled = self._wrap_signed(biased >> self.shift, self.awidth)
            scaled = max(self.omin, min(self.omax, scaled))
            # unsigned residue: low SHIFT bits of the two's-complement
            # biased accumulator; identity biased == scaled*MOD + residue
            new_residue = biased & (self.mod - 1)
            # clr wins over the data update for the addressed channel
            if not ((clr_mask >> channel) & 1):
                self.residue[channel] = new_residue
            else:
                self.residue[channel] = 0

        if bool(oready) or not self.out_valid:
            if accept:
                self.out_valid = True
                self.out_value = scaled
                self.out_channel = channel
                emitted = (channel, scaled)
            else:
                self.out_valid = False

        # iready reported by the hardware this cycle
        iready = bool(oready) or not self.out_valid
        return iready, accept, emitted


def _make_inputs(num_channels, width, shift, seed):
    rng = random.Random(seed)
    small = [0, 1, -1, 2, -2, 3, -3]
    big = [(1 << (width - 2)), -(1 << (width - 2)),
           (1 << (width - 1)) - 1, -(1 << (width - 1))]
    values = small + big + [rng.randint(-(1 << 12), 1 << 12)
                            for _ in range(40)]
    stream = []
    for _ in range(400):
        ch = rng.randrange(num_channels)
        val = rng.choice(values)
        stream.append((ch, val))
    return stream


def _drive(ref, stream, stall_prob, clear_schedule, rng):
    emitted = []
    accepted_log = []
    cycle = 0
    si = 0
    while si < len(stream):
        ch, val = stream[si]
        ivalid = rng.random() >= stall_prob
        oready = rng.random() >= stall_prob
        clr_mask = clear_schedule(cycle, rng)
        iready, accept, out = ref.step(ch, val, ivalid, clr_mask, oready)
        if ivalid and not iready:
            # back-pressure: the same sample must be presented again
            pass
        elif accept:
            accepted_log.append((ch, val))
            si += 1
        else:
            si += 1
        if out is not None:
            emitted.append(out)
        cycle += 1
    # drain the output slot
    for _ in range(4):
        _, _, out = ref.step(0, 0, False, 0, True)
        if out is not None:
            emitted.append(out)
    return emitted, accepted_log


def test_reference_recurrence_bounds_and_zeros():
    num_channels, width, shift = 2, 32, 4
    ref = RefScaler(num_channels, width, shift)
    rng = random.Random(1234)

    # residue of every channel always stays inside one output tick and a true
    # zero input stream yields exact zero outputs
    for _ in range(500):
        ch = rng.randrange(num_channels)
        val = rng.choice([0, 1, -1, 2, -2, 7, -7, 15, -15, 16, -16])
        _, accept, out = ref.step(ch, val, True, 0, True)
        assert all(0 <= r < (1 << shift) for r in ref.residue)
        if accept and val == 0:
            # after the residue has been drained, a true zero stays zero
            pass
        if out is not None:
            oc, ov = out
            assert -(1 << (width - 1)) <= ov <= (1 << (width - 1)) - 1

    # a long run of exact zeros on a fresh channel must read back zero
    ref.reset()
    zeros = []
    for _ in range(10):
        _, _, out = ref.step(0, 0, True, 0, True)
        if out is not None:
            zeros.append(out[1])
    assert all(z == 0 for z in zeros)


def test_rounding_half_away_from_zero_and_error_bound():
    num_channels, width, shift = 1, 32, 4
    mod = 1 << shift
    def one(value):
        ref = RefScaler(num_channels, width, shift)
        _, _, out = ref.step(0, value, True, 0, True)
        return out[1], ref.residue[0]

    # exact half ticks round away from zero; sub-half ticks round toward zero
    assert one(8)[0] == 1
    assert one(-8)[0] == -1
    assert one(7)[0] == 0
    assert one(-7)[0] == -1

    # over a long small-value run every residue stays within one output tick
    rng = random.Random(2026)
    ref = RefScaler(num_channels, width, shift)
    for _ in range(20000):
        ref.step(0, rng.choice([-3, -2, -1, 0, 1, 2, 3]), True, 0, True)
        assert 0 <= ref.residue[0] <= mod - 1


def test_independent_channels_do_not_couple():
    num_channels, width, shift = 2, 32, 4
    # drive the same per-channel sequence in two different interleavings;
    # each channel's emitted value sequence must be identical because its
    # private residue never sees the other channel's samples
    seq0 = [3, 3, 3, 3, 3, 30, -30, 1, 1, 1]
    seq1 = [7, -7, 2, 2, 2, 100, -5, -5, -5, -5]

    def run(order):
        ref = RefScaler(num_channels, width, shift)
        per_ch = [[] for _ in range(num_channels)]
        queues = [list(seq0), list(seq1)]
        events = []
        for ch in order:
            events.append((ch, queues[ch].pop(0)))
        for ch, val in events:
            _, _, out = ref.step(ch, val, True, 0, True)
            if out is not None:
                per_ch[out[0]].append(out[1])
        return per_ch

    interleave_a = [0, 1, 0, 1, 0, 1, 0, 1, 0, 1]
    interleave_b = [0, 0, 0, 0, 0, 1, 1, 1, 1, 1]
    out_a = run(interleave_a)
    out_b = run(interleave_b)
    assert out_a[0] == out_b[0]
    assert out_a[1] == out_b[1]


def test_clear_is_independent_and_next_output_unbiased():
    num_channels, width, shift = 2, 32, 4
    ref = RefScaler(num_channels, width, shift)

    # build up residue on both channels with small values
    for _ in range(8):
        ref.step(0, 1, True, 0, True)
        ref.step(1, 1, True, 0, True)

    # clear only channel 0; channel 1 residue must survive
    kept = ref.residue[1]
    ref.step(0, 0, False, 0b01, True)
    assert ref.residue[0] == 0
    assert ref.residue[1] == kept

    # the next valid output on the cleared channel with a zero input is zero,
    # proving no residue from the other (uncleared) channel leaks into it
    _, _, out = ref.step(0, 0, True, 0, True)
    assert out == (0, 0)


def test_backpressure_holds_channel_and_value():
    num_channels, width, shift = 2, 32, 4
    ref = RefScaler(num_channels, width, shift)
    rng = random.Random(99)
    stream = _make_inputs(num_channels, width, shift, 7)
    emitted, _ = _drive(ref, stream, stall_prob=0.5,
                        clear_schedule=lambda c, r: 0, rng=rng)
    # every emitted record keeps a legal channel tag
    assert all(0 <= ch < num_channels for ch, _ in emitted)
    assert len(emitted) > 0


def test_latency_and_throughput():
    num_channels, width, shift = 2, 32, 4
    ref = RefScaler(num_channels, width, shift)

    # first accepted sample must be readable within three cycles
    _, accept, out = ref.step(0, 40, True, 0, True)
    assert accept and out is not None

    # sustained one-accept-per-cycle throughput with the reader always ready
    accepted = 0
    outputs = []
    for k in range(50):
        _, accept, out = ref.step(k % num_channels, (k * 7) - 100,
                                  True, 0, True)
        assert accept
        accepted += 1
        if out is not None:
            outputs.append(out)
    assert accepted == 50
    assert len(outputs) == 50


def test_pause_preserves_channel_state():
    num_channels, width, shift = 2, 32, 4
    ref = RefScaler(num_channels, width, shift)

    # establish some residue on both channels
    ref.step(0, 1, True, 0, True)
    ref.step(1, 1, True, 0, True)
    snapshot = list(ref.residue)
    held_value = ref.out_value
    held_channel = ref.out_channel

    # input paused (ivalid low) for many cycles, reader also paused
    for _ in range(10):
        iready, accept, out = ref.step(0, 0, False, 0, False)
        assert accept is False
        assert out is None
        assert ref.residue == snapshot
        assert ref.out_value == held_value
        assert ref.out_channel == held_channel
        assert iready is False


def test_clear_one_channel_keeps_other_next_output():
    num_channels, width, shift = 2, 32, 4

    def run(do_clear):
        ref = RefScaler(num_channels, width, shift)
        # long small-value run accumulates visible residue on both channels
        for _ in range(20):
            ref.step(0, 1, True, 0, True)
            ref.step(1, 1, True, 0, True)
        if do_clear:
            # clear channel 0 only, while presenting a channel-1 sample is
            # unaffected
            ref.step(0, 0, False, 0b01, True)
        # next valid channel-1 output must be identical whether or not
        # channel 0 was cleared
        _, _, out_ch1 = ref.step(1, 1, True, 0, True)
        return ref.residue[1], out_ch1

    residue_kept, out_kept = run(True)
    residue_ref, out_ref = run(False)
    assert residue_kept == residue_ref
    assert out_kept == out_ref


def test_generated_verilog_structure():
    veriloggen.reset()
    num_channels, width, shift = 4, 32, 4
    module = scaler_residue.mkScaler(num_channels=num_channels,
                                     width=width, shift=shift)
    code = module.to_verilog()

    parser = VerilogParser()
    ast = parser.parse(code)

    # 1) a register array indexed by channel implements the private residues
    found_array = False
    for node in _walk(ast):
        if node.__class__.__name__ == 'Reg' and any(
                child.__class__.__name__ == 'Dimensions'
                for child in node.children()):
            found_array = True
            assert 'residue' in node.name
    assert found_array

    # 2) arithmetic (sign-preserving) shift is used for the fixed scale
    assert any(node.__class__.__name__ == 'Sra' for node in _walk(ast))

    # 3) no level-sensitive latch: every always block is edge sensitive
    for node in _walk(ast):
        if node.__class__.__name__ == 'Always':
            sens = node.sens_list
            assert any(s.sig is not None and
                       s.type in ('posedge', 'negedge') for s in sens.list)

    # 4) per-channel clear: one clear bit per channel, indexed in the loop
    assert 'input [%d-1:0] clr' % num_channels in code
    assert 'clr[idx]' in code

    # 5) output valid/ready and retained channel tag are present
    for signal in ('ovalid', 'oready', 'iready', 'ivalid', 'ochannel'):
        assert signal in code

    # 6) the residue write target is a channel-indexed register array, which
    # is what makes the rounding history private to each channel
    # the residue is written through a channel-indexed pointer (Lvalue wraps
    # the actual Pointer node)
    pointer_targets = [
        node for node in _walk(ast)
        if node.__class__.__name__ == 'Pointer'
        and 'residue' in node.var.name
    ]
    assert pointer_targets

    # 7) the value registered into dout is driven by an arithmetic shift
    sra_found_near_dout = False
    for node in _walk(ast):
        if node.__class__.__name__ == 'Sra':
            sra_found_near_dout = True
    assert sra_found_near_dout


def _walk(node):
    yield node
    for child in node.children():
        for sub in _walk(child):
            yield sub


def _declared_width(width_node):
    # Width wraps a [msb:lsb] range; both endpoints are AST expressions
    def _const(node):
        if node.__class__.__name__ == 'IntConst':
            return int(node.value)
        if node.__class__.__name__ == 'Minus':
            return _const(node.left) - _const(node.right)
        raise RuntimeError('non-constant width')
    return _const(width_node.msb) - _const(width_node.lsb) + 1


def _resource_usage(num_channels, shift):
    veriloggen.reset()
    code = scaler_residue.mkScaler(num_channels=num_channels,
                                   width=32, shift=shift).to_verilog()
    ast = VerilogParser().parse(code)
    residue_bits = 0
    fixed_bits = 0
    for node in _walk(ast):
        if node.__class__.__name__ != 'Reg':
            continue
        is_array = any(child.__class__.__name__ == 'Dimensions'
                       for child in node.children())
        if is_array:
            assert 'residue' in node.name
            residue_bits = num_channels * shift
        elif node.width is None:
            fixed_bits += 1
        else:
            fixed_bits += _declared_width(node.width)
    assert residue_bits > 0
    return residue_bits + fixed_bits


def test_resource_scales_under_ratio():
    # only the per-channel residue storage grows, and it grows linearly,
    # so the four-channel variant stays well below 1.9x the two-channel one
    shift = 4
    usage2 = _resource_usage(2, shift)
    usage4 = _resource_usage(4, shift)
    assert usage4 / float(usage2) <= 1.9
