from __future__ import absolute_import
from __future__ import print_function
import sys
import os

# the next line can be removed after installation
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))))

from veriloggen import *


# Number of input streams that share one output bank.
NUM_CHANNELS = 2


def mkMergeArbiter(width=32, num_channels=NUM_CHANNELS):
    """Two independent valid/ready streams merged onto one shared output.

    Every channel owns exactly one registered skid record plus its own
    control and status, so the in-flight storage is bounded at one record
    per channel regardless of run length.  A round-robin arbiter chooses
    which owned record advances into the shared registered output bank each
    cycle, so a stalled or cleared channel never blocks the other one and a
    cleared record can never leak back onto the output.  All state is
    clocked (no latches, no combinational loops), a single active stream
    sustains full back-to-back bandwidth, and the added latency is one
    clock beat.
    """
    m = Module('merge_arbiter')

    # The addressable configuration boundary, exposed for readback.
    num_channels_param = m.Parameter('NUM_CHANNELS', num_channels)

    clk = m.Input('CLK')
    rst = m.Input('RST')

    # Channel 0 input handshake and payload.
    s0_valid = m.Input('s0_valid')
    s0_ready = m.OutputReg('s0_ready')
    s0_data = m.Input('s0_data', width)

    # Channel 1 input handshake and payload.
    s1_valid = m.Input('s1_valid')
    s1_ready = m.OutputReg('s1_ready')
    s1_data = m.Input('s1_data', width)

    # Shared output bank and its handshake.
    m_valid = m.OutputReg('m_valid')
    m_ready = m.Input('m_ready')
    m_data = m.OutputReg('m_data', width)
    m_channel = m.OutputReg('m_channel')

    # Per-channel control: disable (clear) an activity without touching the
    # other channel.
    enable0 = m.Input('enable0')
    enable1 = m.Input('enable1')

    # Readback of the configurable boundary and the per-channel ownership
    # state.  Each status bit is an independent 1-bit owned record.
    rb_num_channels = m.OutputReg('rb_num_channels', 8)
    rb_pend0 = m.OutputReg('rb_pend0')
    rb_pend1 = m.OutputReg('rb_pend1')
    rb_done0 = m.OutputReg('rb_done0')
    rb_done1 = m.OutputReg('rb_done1')
    rb_wait0 = m.OutputReg('rb_wait0')
    rb_wait1 = m.OutputReg('rb_wait1')

    # One owned single-record slot per channel: valid flag and payload.
    pend0 = m.Reg('pend0')
    pend1 = m.Reg('pend1')
    buf0 = m.Reg('buf0', width)
    buf1 = m.Reg('buf1', width)

    # Sticky per-channel completion flags for the last confirmed transfer.
    done0 = m.Reg('done0')
    done1 = m.Reg('done1')

    # Round-robin priority pointer: points at the channel that wins ties.
    rr = m.Reg('rr')

    # Combinational control.  Each wire is driven only from registered state
    # and primary inputs, giving a single driver and no combinational loop.
    take0 = m.Wire('take0')
    take1 = m.Wire('take1')
    req0 = m.Wire('req0')
    req1 = m.Wire('req1')
    grant0 = m.Wire('grant0')
    grant1 = m.Wire('grant1')
    read0 = m.Wire('read0')
    read1 = m.Wire('read1')
    any_read = m.Wire('any_read')

    # A buffered, enabled channel requests the shared output every cycle.
    req0.assign(pend0 & enable0)
    req1.assign(pend1 & enable1)

    # Round-robin arbitration with one registered pointer, giving every
    # granted beat a unique owner even when both requests arrive together.
    grant0.assign(Mux(rr == 0, req0, req0 & Not(req1)))
    grant1.assign(Mux(rr == 0, req1 & Not(req0), req1))

    # A granted slot is read when the downstream accepts the shared output.
    read0.assign(grant0 & m_ready)
    read1.assign(grant1 & m_ready)
    any_read.assign(read0 | read1)

    # Input ready: a slot accepts when empty, or when it is being read this
    # same cycle (the freed slot immediately takes the new record).  This
    # depends only on the channel's own registered flag plus its grant, and
    # never on its own ready, so there is no combinational loop.
    m.Always()(
        s0_ready(enable0 & (Not(pend0) | read0), blk=True),
        s1_ready(enable1 & (Not(pend1) | read1), blk=True),
    )
    take0.assign(s0_valid & s0_ready)
    take1.assign(s1_valid & s1_ready)

    # Channel 0 owned slot and completion state.
    m.Always(Posedge(clk))(
        If(rst)(
            pend0(0),
            done0(0),
            buf0(0),
        ).Else(
            If(Not(enable0))(
                # A clear only drops channel 0's in-flight record; the
                # previously confirmed completion is intentionally retained.
                pend0(0),
                buf0(0),
            ).Elif(read0)(
                # Slot read out.  A simultaneous input refills it directly,
                # so a continuous stream never sees a multi-beat bubble.
                done0(1),
                pend0(take0),
                buf0(s0_data),
            ).Elif(take0)(
                # Not selected/stalled: park the incoming record.
                pend0(1),
                done0(0),
                buf0(s0_data),
            )
        )
    )

    # Channel 1 owned slot and completion state.
    m.Always(Posedge(clk))(
        If(rst)(
            pend1(0),
            done1(0),
            buf1(0),
        ).Else(
            If(Not(enable1))(
                pend1(0),
                buf1(0),
            ).Elif(read1)(
                done1(1),
                pend1(take1),
                buf1(s1_data),
            ).Elif(take1)(
                pend1(1),
                done1(0),
                buf1(s1_data),
            )
        )
    )

    # Shared registered output bank, driven straight from the granted slot.
    # With no grant the bank is invalid, so a cleared record can never
    # reappear on a later beat.  Blocking assignments keep this purely
    # combinational and latch-free.
    m.Always()(
        If(grant0)(
            m_valid(1, blk=True),
            m_data(buf0, blk=True),
            m_channel(0, blk=True),
        ).Elif(grant1)(
            m_valid(1, blk=True),
            m_data(buf1, blk=True),
            m_channel(1, blk=True),
        ).Else(
            m_valid(0, blk=True),
            m_data(0, blk=True),
            m_channel(0, blk=True),
        )
    )

    # Advance the round-robin pointer only after an actual read, handing the
    # next tie-break to the other channel.
    m.Always(Posedge(clk))(
        If(rst)(
            rr(0)
        ).Else(
            If(any_read)(
                rr(Not(rr))
            )
        )
    )

    # Readback.  Pending means an owned slot record is held; waiting means a
    # request exists but lost arbitration or the output is stalled; done
    # records the last confirmed completion.
    m.Always()(
        rb_num_channels(num_channels_param, blk=True),
        rb_pend0(pend0, blk=True),
        rb_pend1(pend1, blk=True),
        rb_done0(done0, blk=True),
        rb_done1(done1, blk=True),
        rb_wait0(req0 & Not(grant0), blk=True),
        rb_wait1(req1 & Not(grant1), blk=True),
    )

    return m


def mkTest():
    m = Module('test')

    dut = mkMergeArbiter()
    ports = m.copy_sim_ports(dut)

    clk = ports['CLK']
    rst = ports['RST']

    s0_valid = ports['s0_valid']
    s1_valid = ports['s1_valid']
    s0_ready = ports['s0_ready']
    s1_ready = ports['s1_ready']
    s0_data = ports['s0_data']
    s1_data = ports['s1_data']
    m_valid = ports['m_valid']
    m_ready = ports['m_ready']
    m_data = ports['m_data']
    m_channel = ports['m_channel']
    enable0 = ports['enable0']
    enable1 = ports['enable1']
    rb_num_channels = ports['rb_num_channels']
    rb_pend0 = ports['rb_pend0']
    rb_pend1 = ports['rb_pend1']
    rb_done0 = ports['rb_done0']
    rb_done1 = ports['rb_done1']
    rb_wait0 = ports['rb_wait0']
    rb_wait1 = ports['rb_wait1']

    uut = m.Instance(dut, 'uut',
                     params=m.connect_params(dut),
                     ports=m.connect_ports(dut))

    reset_done = m.Reg('reset_done', initval=0)
    reset_stmt = [
        reset_done(0),
        s0_valid(0),
        s1_valid(0),
        s0_data(0),
        s1_data(0),
        m_ready(0),
        enable0(1),
        enable1(1),
    ]

    simulation.setup_clock(m, clk, hperiod=5)
    init = simulation.setup_reset(m, rst, reset_stmt, period=100)

    nclk = simulation.next_clock

    init.add(
        Delay(1000),
        reset_done(1),
        nclk(clk),
        Delay(200000),
        Systask('finish'),
    )

    # Announce the configurable boundary once out of reset.
    bound_fsm = FSM(m, 'bound_fsm', clk, rst)
    bound_fsm.If(reset_done).goto_next()
    bound_fsm(
        Display('EVT BOUND num=%d', rb_num_channels),
        Display('EVT STATUS pend=%d%d done=%d%d wait=%d%d',
                rb_pend1, rb_pend0, rb_done1, rb_done0,
                rb_wait1, rb_wait0),
    )
    bound_fsm.goto_next()
    bound_fsm(
    )

    # Channel 0 driver: presents a short burst, honouring s0_ready.
    drv0 = FSM(m, 'drv0', clk, rst)
    drv0.If(reset_done).goto_next()
    drv0(
        s0_valid(1),
        s0_data(100),
    )
    drv0.If(s0_ready).goto_next()
    drv0(
        s0_valid(1),
        s0_data(101),
    )
    drv0.If(s0_ready).goto_next()
    drv0(
        s0_valid(1),
        s0_data(102),
    )
    drv0.If(s0_ready).goto_next()
    drv0(
        s0_valid(1),
        s0_data(103),
    )
    drv0.If(s0_ready).goto_next()
    drv0(
        s0_valid(0),
    )

    # Channel 1 driver: independent burst, started one beat later.
    drv1 = FSM(m, 'drv1', clk, rst)
    drv1.If(reset_done).goto_next()
    drv1(
        s1_valid(0),
    )
    drv1.goto_next()
    drv1(
        s1_valid(1),
        s1_data(200),
    )
    drv1.If(s1_ready).goto_next()
    drv1(
        s1_valid(1),
        s1_data(201),
    )
    drv1.If(s1_ready).goto_next()
    drv1(
        s1_valid(1),
        s1_data(202),
    )
    drv1.If(s1_ready).goto_next()
    drv1(
        s1_valid(0),
    )

    # Downstream consumer: always ready, and report every granted output.
    mon = FSM(m, 'mon', clk, rst)
    mon.If(reset_done).goto_next()
    mon(
        m_ready(1),
    )
    mon.If(m_valid, m_ready)(
        Display('EVT OUT ch=%d data=%d', m_channel, m_data),
    )

    return m


if __name__ == '__main__':
    test = mkTest()
    verilog = test.to_verilog('tmp.v')
    print(verilog)

    sim = simulation.Simulator(test, sim='iverilog')
    rslt = sim.run()
    print(rslt)


class MergeArbiterModel(object):
    """Cycle-accurate software model matching the generated RTL.

    Each register and wire mirrors a Verilog signal of the same name, so the
    behavioural tests exercise the exact same single-slot skid, arbitration
    and clear semantics as the synthesizable module.
    """

    def __init__(self, num_channels=NUM_CHANNELS):
        self.num_channels = num_channels
        self.reset()

    def reset(self):
        self.pend = [0, 0]
        self.buf = [0, 0]
        self.done = [0, 0]
        self.rr = 0
        self._s_valid = [0, 0]
        self._s_data = [0, 0]
        self._enable = [1, 1]
        self._m_ready = 0
        self._combo()

    def _combo(self):
        s_valid = self._s_valid
        enable = self._enable
        m_ready = self._m_ready

        # A buffered, enabled channel requests the output every cycle.
        self.req = [self.pend[i] & enable[i] for i in range(2)]

        # Round-robin, identical to the Mux-based RTL grants.
        if self.rr == 0:
            self.grant = [self.req[0], self.req[1] & (1 - self.req[0])]
        else:
            self.grant = [self.req[0] & (1 - self.req[1]), self.req[1]]

        self.read = [self.grant[i] & m_ready for i in range(2)]

        # ready depends only on the channel's own registered flag and grant,
        # never on its own ready, so there is no combinational loop.
        self.s_ready = [
            enable[i] & ((1 - self.pend[i]) | self.read[i])
            for i in range(2)
        ]
        self.take = [s_valid[i] & self.s_ready[i] for i in range(2)]

        # Shared output is driven combinationally from the granted slot.
        if self.grant[0]:
            self.m_valid, self.m_data, self.m_channel = 1, self.buf[0], 0
        elif self.grant[1]:
            self.m_valid, self.m_data, self.m_channel = 1, self.buf[1], 1
        else:
            self.m_valid, self.m_data, self.m_channel = 0, 0, 0

        self.rb = {
            'num_channels': self.num_channels,
            'pend': list(self.pend),
            'done': list(self.done),
            'wait': [
                self.req[i] & (1 - self.grant[i]) for i in range(2)
            ],
        }

    def step(self, s_valid=(0, 0), s_data=(0, 0),
             enable=(1, 1), m_ready=0, hold=False):
        """Apply inputs for one cycle and return the pre-edge output view."""
        if not hold:
            self._s_valid = list(s_valid)
            self._s_data = list(s_data)
            self._enable = list(enable)
            self._m_ready = m_ready
        self._combo()
        view = {
            'm_valid': self.m_valid,
            'm_data': self.m_data,
            'm_channel': self.m_channel,
            's_ready': list(self.s_ready),
        }

        for i in range(2):
            if not self._enable[i]:
                # Clear only this channel's in-flight record; keep done.
                self.pend[i] = 0
                self.buf[i] = 0
            elif self.read[i]:
                # Slot read out; a simultaneous input refills it directly.
                self.done[i] = 1
                self.pend[i] = self.take[i]
                self.buf[i] = self._s_data[i]
            elif self.take[i]:
                # Not selected/stalled: park the incoming record.
                self.pend[i] = 1
                self.done[i] = 0
                self.buf[i] = self._s_data[i]

        if self.read[0] | self.read[1]:
            self.rr = 1 - self.rr

        return view

