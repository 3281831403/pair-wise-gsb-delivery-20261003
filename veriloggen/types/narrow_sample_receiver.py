from __future__ import absolute_import
from __future__ import print_function

import collections

import veriloggen.core.vtypes as vtypes
from veriloggen.core.module import Module
from veriloggen.seq.seq import Seq


MODE_STANDARD = 0
MODE_LEFT_JUSTIFIED = 1

I2S_STANDARD = MODE_STANDARD
I2S_LEFT_JUSTIFIED = MODE_LEFT_JUSTIFIED


def _clog2(value):
    if value <= 1:
        return 1
    width = 0
    value = value - 1
    while value:
        width += 1
        value >>= 1
    return width


def _get(kwargs, names, default):
    for name in names:
        if name in kwargs:
            return kwargs.pop(name)
    return default


def _make_param(value, name):
    if isinstance(value, int):
        return value
    return value


def mkNarrowSampleReceiverDefinition(name='NarrowSampleReceiver',
                                     data_width=16, slot_width=None,
                                     depth=4,
                                     with_valid=True, with_mode=True,
                                     **kwargs):
    """Create a synthesizable stereo serial-sample receiver.

    The serial source marks the current channel with ``channel``.  A new
    channel starts when that level changes.  In left-justified mode the bit
    present on the change cycle is the first (MSB) bit of the new word.  In
    standard mode the change-cycle bit is still the last bit of the old word
    (or padding), and the first bit of the new word is the next valid bit.

    Only ``data_width`` bits are retained from a physical slot.  Any remaining
    bits before the next channel change are padding and are discarded.  A
    channel change before a word is complete invalidates that partial word.
    The framing mode is latched when a word starts, so changing ``mode`` in
    the middle of a word affects only the next word.

    Each channel has an independent small FIFO.  ``*_valid`` is high while a
    complete word is available; ``*_ready`` consumes it.  ``*_full`` reports
    that no more complete words fit.  A write attempt while full produces a
    one-cycle ``*_overflow``.  An incomplete word produces a one-cycle
    ``*_invalid`` on its actual channel.
    """

    data_width = _get(kwargs, ('word_width', 'sample_width', 'width'), data_width)
    slot_width = _get(kwargs, ('physical_slot_width', 'slot'), slot_width)
    depth = _get(kwargs, ('fifo_depth', 'buffer_depth'), depth)

    if not isinstance(data_width, int) or data_width < 1:
        raise ValueError('data_width must be a positive integer')
    if slot_width is None:
        slot_width = data_width
    if slot_width < data_width:
        raise ValueError('slot_width must not be smaller than data_width')
    if not isinstance(depth, int) or depth < 1:
        raise ValueError('depth must be a positive integer')

    m = Module(name)
    clk = m.Input('CLK')
    rst = m.Input('RST')
    din = m.Input('din')
    cvalid = m.Input('valid') if with_valid else None
    channel = m.Input('channel')
    mode = m.Input('mode') if with_mode else None

    left_ready = m.Input('left_ready')
    right_ready = m.Input('right_ready')

    left_data = m.Output('left_data', data_width)
    right_data = m.Output('right_data', data_width)
    left_valid = m.Output('left_valid')
    right_valid = m.Output('right_valid')
    left_empty = m.Output('left_empty')
    right_empty = m.Output('right_empty')
    left_full = m.Output('left_full')
    right_full = m.Output('right_full')
    left_overflow = m.Output('left_overflow')
    right_overflow = m.Output('right_overflow')
    left_invalid = m.Output('left_invalid')
    right_invalid = m.Output('right_invalid')
    full = m.Output('full')
    all_full = m.Output('all_full')

    if cvalid is None:
        cvalid = m.Wire('valid_const')
        cvalid.assign(1)
    if mode is None:
        mode = m.Wire('mode_const')
        mode.assign(MODE_STANDARD)

    count_width = max(1, _clog2(data_width + 1))
    index_width = max(1, _clog2(depth))
    fifo_count_width = max(1, _clog2(depth + 1))

    channel_d = m.Reg('channel_d', initval=0)
    sync_seen = m.Reg('sync_seen', initval=0)
    active = m.Reg('active', initval=0)
    armed = m.Reg('armed', initval=0)
    bit_count = m.Reg('bit_count', count_width, initval=0)
    shift = m.Reg('shift', data_width, initval=0)
    word_mode = m.Reg('word_mode', initval=MODE_STANDARD)
    word_channel = m.Reg('word_channel', initval=0)

    left_mem = m.Reg('left_mem', data_width, depth)
    right_mem = m.Reg('right_mem', data_width, depth)
    left_head = m.Reg('left_head', index_width, initval=0)
    right_head = m.Reg('right_head', index_width, initval=0)
    left_tail = m.Reg('left_tail', index_width, initval=0)
    right_tail = m.Reg('right_tail', index_width, initval=0)
    left_count = m.Reg('left_count', fifo_count_width, initval=0)
    right_count = m.Reg('right_count', fifo_count_width, initval=0)

    def next_index(value):
        if depth == 1:
            return vtypes.Int(0)
        return vtypes.Mux(value == depth - 1, vtypes.Int(0), value + 1)

    def last_index(value):
        if depth == 1:
            return vtypes.Int(0)
        return vtypes.Mux(value == 0, vtypes.Int(depth - 1), value - 1)

    left_head_next_index = next_index(left_head)
    right_head_next_index = next_index(right_head)
    left_tail_next_index = next_index(left_tail)
    right_tail_next_index = next_index(right_tail)

    channel_changed = m.Wire('channel_changed')
    channel_changed.assign(channel != channel_d)
    startup = m.Wire('startup')
    startup.assign(vtypes.Ands(vtypes.Not(sync_seen), cvalid))
    boundary = m.Wire('boundary')
    boundary.assign(vtypes.Ors(channel_changed, startup))

    word_next = m.Wire('word_next', data_width)
    if data_width == 1:
        word_next.assign(din)
    else:
        word_next.assign(vtypes.Cat(shift[data_width - 2:0], din))

    old_std_consume = m.Wire('old_std_consume')
    old_std_consume.assign(vtypes.Ands(
        active, boundary, cvalid, word_mode == MODE_STANDARD,
        bit_count < data_width))
    old_std_done = m.Wire('old_std_done')
    old_std_done.assign(vtypes.Ands(
        old_std_consume, bit_count == data_width - 1))
    old_invalid = m.Wire('old_invalid')
    old_invalid.assign(vtypes.Ands(active, boundary,
                                   vtypes.Not(old_std_done)))

    new_lj_start = m.Wire('new_lj_start')
    new_lj_start.assign(vtypes.Ands(
        boundary, cvalid, mode == MODE_LEFT_JUSTIFIED))
    armed_start = m.Wire('armed_start')
    armed_start.assign(vtypes.Ands(
        vtypes.Not(boundary), armed, cvalid, vtypes.Not(active)))
    normal_consume = m.Wire('normal_consume')
    normal_consume.assign(vtypes.Ands(
        vtypes.Not(boundary), active, cvalid,
        bit_count < data_width))
    normal_done = m.Wire('normal_done')
    normal_done.assign(vtypes.Ands(
        normal_consume, bit_count == data_width - 1))

    immediate_word = m.Wire('immediate_word', data_width)
    immediate_word.assign(vtypes.Mux(data_width == 1, din, vtypes.Int(0, data_width)))

    # A one-bit word completes on the cycle where it starts.
    new_lj_done = m.Wire('new_lj_done')
    new_lj_done.assign(vtypes.Ands(new_lj_start, data_width == 1))
    armed_done = m.Wire('armed_done')
    armed_done.assign(vtypes.Ands(armed_start, data_width == 1))

    old_write = m.Wire('old_write')
    old_write.assign(old_std_done)
    new_write = m.Wire('new_write')
    new_write.assign(vtypes.Ors(new_lj_done, armed_done))
    normal_write = m.Wire('normal_write')
    normal_write.assign(normal_done)

    old_write_channel = word_channel
    new_write_channel = m.Wire('new_write_channel')
    new_write_channel.assign(vtypes.Mux(new_lj_done, channel, channel))
    new_write_data = immediate_word
    normal_write_channel = word_channel

    left_write = m.Wire('left_write')
    right_write = m.Wire('right_write')
    left_write_data = m.Wire('left_write_data', data_width)
    right_write_data = m.Wire('right_write_data', data_width)

    left_write.assign(vtypes.Ors(
        vtypes.Ands(old_write, old_write_channel == 0),
        vtypes.Ands(new_write, new_write_channel == 0),
        vtypes.Ands(normal_write, normal_write_channel == 0),
    ))
    right_write.assign(vtypes.Ors(
        vtypes.Ands(old_write, old_write_channel == 1),
        vtypes.Ands(new_write, new_write_channel == 1),
        vtypes.Ands(normal_write, normal_write_channel == 1),
    ))

    left_write_data.assign(vtypes.Mux(
        vtypes.Ands(old_write, old_write_channel == 0), word_next,
        vtypes.Mux(
            vtypes.Ands(new_write, new_write_channel == 0), new_write_data,
            word_next)))
    right_write_data.assign(vtypes.Mux(
        vtypes.Ands(old_write, old_write_channel == 1), word_next,
        vtypes.Mux(
            vtypes.Ands(new_write, new_write_channel == 1), new_write_data,
            word_next)))

    left_empty.assign(left_count == 0)
    right_empty.assign(right_count == 0)
    left_full.assign(left_count == depth)
    right_full.assign(right_count == depth)
    left_valid.assign(vtypes.Not(left_empty))
    right_valid.assign(vtypes.Not(right_empty))
    full.assign(vtypes.Ors(left_full, right_full))
    all_full.assign(vtypes.Ands(left_full, right_full))

    left_read = m.Wire('left_read')
    right_read = m.Wire('right_read')
    left_read.assign(vtypes.Ands(left_ready, vtypes.Not(left_empty)))
    right_read.assign(vtypes.Ands(right_ready, vtypes.Not(right_empty)))

    left_data.assign(vtypes.Mux(left_empty, vtypes.Int(0, data_width),
                                left_mem[left_head]))
    right_data.assign(vtypes.Mux(right_empty, vtypes.Int(0, data_width),
                                 right_mem[right_head]))

    left_overflow.assign(vtypes.Ands(left_write, left_full))
    right_overflow.assign(vtypes.Ands(right_write, right_full))
    left_invalid.assign(vtypes.Ands(old_invalid, word_channel == 0))
    right_invalid.assign(vtypes.Ands(old_invalid, word_channel == 1))

    left_count_inc = vtypes.Ands(left_write, vtypes.Not(left_full))
    right_count_inc = vtypes.Ands(right_write, vtypes.Not(right_full))

    left_count_next = m.Wire('left_count_next', fifo_count_width)
    right_count_next = m.Wire('right_count_next', fifo_count_width)
    left_count_next.assign(vtypes.Mux(
        vtypes.Ands(left_count_inc, left_read), left_count,
        vtypes.Mux(left_count_inc, left_count + 1,
                   vtypes.Mux(left_read, left_count - 1, left_count))))
    right_count_next.assign(vtypes.Mux(
        vtypes.Ands(right_count_inc, right_read), right_count,
        vtypes.Mux(right_count_inc, right_count + 1,
                   vtypes.Mux(right_read, right_count - 1, right_count))))

    next_active = m.Wire('next_active')
    next_armed = m.Wire('next_armed')
    next_bit_count = m.Wire('next_bit_count', count_width)
    next_shift = m.Wire('next_shift', data_width)
    next_mode = m.Wire('next_mode')
    next_word_channel = m.Wire('next_word_channel')
    next_sync_seen = m.Wire('next_sync_seen')

    # State priority is: boundary, armed word start, normal bit, hold.
    next_sync_seen.assign(vtypes.Ors(sync_seen, boundary))
    next_active.assign(vtypes.Mux(
        boundary,
        vtypes.Ands(new_lj_start, data_width > 1),
        vtypes.Mux(
            armed_start,
            data_width > 1,
            vtypes.Mux(normal_done, 0, active))))
    next_armed.assign(vtypes.Mux(
        boundary,
        vtypes.Mux(new_lj_start, vtypes.Int(0), vtypes.Int(1)),
        vtypes.Mux(
            armed_start,
            vtypes.Int(0),
            vtypes.Mux(normal_done, 0, armed))))
    next_bit_count.assign(vtypes.Mux(
        boundary,
        vtypes.Mux(new_lj_start, vtypes.Int(1), vtypes.Int(0)),
        vtypes.Mux(
            armed_start,
            vtypes.Int(1),
            vtypes.Mux(normal_consume, bit_count + 1, bit_count))))
    next_shift.assign(vtypes.Mux(
        boundary,
        vtypes.Mux(new_lj_start, word_next, vtypes.Int(0, data_width)),
        vtypes.Mux(
            vtypes.Ors(armed_start, normal_consume),
            word_next,
            shift)))
    next_mode.assign(vtypes.Mux(
        boundary,
        vtypes.Mux(new_lj_start, mode, word_mode),
        vtypes.Mux(armed_start, mode, word_mode)))
    next_word_channel.assign(vtypes.Mux(
        boundary,
        vtypes.Mux(new_lj_start, channel, word_channel),
        vtypes.Mux(armed_start, channel, word_channel)))

    seq = Seq(m, 'narrow_sample_receiver_seq', clk, rst)
    seq(
        channel_d(channel),
        sync_seen(next_sync_seen),
        active(next_active),
        armed(next_armed),
        bit_count(next_bit_count),
        shift(next_shift),
        word_mode(next_mode),
        word_channel(next_word_channel),
        left_count(left_count_next),
        right_count(right_count_next),
        left_head(vtypes.Mux(left_read, left_head_next_index, left_head)),
        right_head(vtypes.Mux(right_read, right_head_next_index, right_head)),
        left_tail(vtypes.Mux(left_count_inc, left_tail_next_index, left_tail)),
        right_tail(vtypes.Mux(right_count_inc, right_tail_next_index, right_tail)),
    )

    seq.If(vtypes.Ands(left_count_inc, left_write))(
        left_mem[left_tail](left_write_data)
    )
    seq.If(vtypes.Ands(right_count_inc, right_write))(
        right_mem[right_tail](right_write_data)
    )

    return m


def mkNarrowSampleReceiver(name='NarrowSampleReceiver', **kwargs):
    return mkNarrowSampleReceiverDefinition(name=name, **kwargs)


mkNarrowSamplerDefinition = mkNarrowSampleReceiverDefinition
mkNarrowSampler = mkNarrowSampleReceiver
mkI2SReceiverDefinition = mkNarrowSampleReceiverDefinition
mkI2SReceiver = mkNarrowSampleReceiver


class NarrowSampleReceiver(vtypes.VeriloggenNode):
    """Convenience wrapper that instantiates the receiver as a submodule."""

    def __init__(self, m, name='narrow_sample_receiver', clk=None, rst=None,
                 din=None, valid=None, channel=None, mode=None,
                 left_ready=None, right_ready=None,
                 data_width=16, slot_width=None, depth=4, **kwargs):

        self.m = m
        self.name = name

        if clk is None:
            clk = m.Input('CLK')
        if rst is None:
            rst = m.Input('RST')
        if din is None:
            din = m.Input('din')
        if valid is None:
            valid = m.Input('valid')
        if channel is None:
            channel = m.Input('channel')
        if mode is None:
            mode = m.Input('mode')
        if left_ready is None:
            left_ready = m.Input('left_ready')
        if right_ready is None:
            right_ready = m.Input('right_ready')

        definition = mkNarrowSampleReceiverDefinition(
            name + '_definition',
            data_width=data_width, slot_width=slot_width, depth=depth,
            **kwargs)

        ports = collections.OrderedDict()
        ports['CLK'] = clk
        ports['RST'] = rst
        ports['din'] = din
        ports['valid'] = valid
        ports['channel'] = channel
        ports['mode'] = mode
        ports['left_ready'] = left_ready
        ports['right_ready'] = right_ready

        self.left_data = m.Wire(name + '_left_data', data_width)
        self.right_data = m.Wire(name + '_right_data', data_width)
        self.left_valid = m.Wire(name + '_left_valid')
        self.right_valid = m.Wire(name + '_right_valid')
        self.left_empty = m.Wire(name + '_left_empty')
        self.right_empty = m.Wire(name + '_right_empty')
        self.left_full = m.Wire(name + '_left_full')
        self.right_full = m.Wire(name + '_right_full')
        self.left_overflow = m.Wire(name + '_left_overflow')
        self.right_overflow = m.Wire(name + '_right_overflow')
        self.left_invalid = m.Wire(name + '_left_invalid')
        self.right_invalid = m.Wire(name + '_right_invalid')
        self.full = m.Wire(name + '_full')
        self.all_full = m.Wire(name + '_all_full')

        ports['left_data'] = self.left_data
        ports['right_data'] = self.right_data
        ports['left_valid'] = self.left_valid
        ports['right_valid'] = self.right_valid
        ports['left_empty'] = self.left_empty
        ports['right_empty'] = self.right_empty
        ports['left_full'] = self.left_full
        ports['right_full'] = self.right_full
        ports['left_overflow'] = self.left_overflow
        ports['right_overflow'] = self.right_overflow
        ports['left_invalid'] = self.left_invalid
        ports['right_invalid'] = self.right_invalid
        ports['full'] = self.full
        ports['all_full'] = self.all_full

        self.inst = m.Instance(definition, name, ports=ports)

        # Common aliases used by serial receivers and stream endpoints.
        self.data = din
        self.valid_in = valid
        self.lrclk = channel
        self.ws = channel
        self.format = mode
        self.left = self.left_data
        self.right = self.right_data
        self.left_ready_in = left_ready
        self.right_ready_in = right_ready
        self.l_data = self.left_data
        self.r_data = self.right_data
        self.l_valid = self.left_valid
        self.r_valid = self.right_valid
        self.l_full = self.left_full
        self.r_full = self.right_full
        self.l_invalid = self.left_invalid
        self.r_invalid = self.right_invalid


NarrowSampler = NarrowSampleReceiver
I2SReceiver = NarrowSampleReceiver
I2SRx = NarrowSampleReceiver
