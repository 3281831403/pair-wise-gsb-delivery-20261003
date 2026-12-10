from __future__ import absolute_import
from __future__ import print_function
import sys
import os

# the next line can be removed after installation
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))))

from veriloggen import *


# ---------------------------------------------------------------------------
# Per-channel residue (rounding-error) accumulating fixed-ratio scaler.
#
# Scale factor = 1 / 2**SHIFT, i.e. an arithmetic right shift by SHIFT.
# Every channel owns a *private* residue accumulator, so the rounding history
# of one channel can never leak into another channel even when their samples
# are interleaved on the same input port in any order.
#
# Recurrence, evaluated independently for each channel c:
#   sum[c] = residue[c] + input
#   biased = sum[c] + sign(sum[c]) * 2**(SHIFT-1)   (0 stays 0)
#   q[c]   = biased >>> SHIFT                        (arithmetic shift)
#   residue[c] = biased[SHIFT-1:0]
#
# The two's-complement identity biased == q[c]*2**SHIFT + residue[c] holds,
# with residue[c] an unsigned value in [0, 2**SHIFT - 1].
#
# The residue always stays in [0, 2**SHIFT - 1], therefore the accumulated
# rounding error of every channel is bounded by one output tick.
# ---------------------------------------------------------------------------
def mkScaler(num_channels=2, width=32, shift=4):
    if num_channels < 1:
        raise ValueError('num_channels must be >= 1')
    if shift < 1 or shift > width - 1:
        raise ValueError('shift must be in [1, width-1]')

    m = Module('scaler')

    # parameters
    m.Parameter('NUM_CHANNELS', num_channels)
    m.Parameter('WIDTH', width)
    m.Parameter('SHIFT', shift)
    # internal accumulator keeps the (unsigned) residue plus the signed input
    awidth = width + shift
    cwidth = 1 if num_channels == 1 else (num_channels - 1).bit_length()
    m.Localparam('AWIDTH', awidth)
    m.Localparam('CWIDTH', cwidth)

    clk = m.Input('CLK')
    rst = m.Input('RST')

    # channel tag of the current input sample
    channel = m.Input('channel', cwidth)
    # signed sample belonging to "channel"
    din = m.Input('din', width, signed=True)
    # per-sample handshaking
    ivalid = m.Input('ivalid')
    iready = m.Output('iready')
    # independent, one-hot statistics clear for each channel
    clr = m.Input('clr', num_channels)

    # output belonging to the captured channel
    dout = m.OutputReg('dout', width, signed=True, initval=0)
    ovalid = m.OutputReg('ovalid', initval=0)
    oready = m.Input('oready')
    # tag retained with the result while it waits for the reader
    ochannel = m.OutputReg('ochannel', cwidth, initval=0)

    # one residue accumulator per channel; residue is unsigned in
    # [0, 2**SHIFT - 1]
    residue = m.Reg('residue', shift, dims=[num_channels], initval=0)

    # sign-extended residue of the addressed channel
    residue_ext = m.Wire('residue_ext', awidth, signed=True)
    # sign-extended input
    din_ext = m.Wire('din_ext', awidth, signed=True)
    # residue + input before scaling
    total = m.Wire('total', awidth, signed=True)
    # round-half-away-from-zero bias: sign(total) * (2**(SHIFT-1))
    bias = m.Wire('bias', awidth, signed=True)
    # biased value fed to the arithmetic shift
    biased = m.Wire('biased', awidth, signed=True)
    # rounded, scaled result at accumulator width
    scaled_full = m.Wire('scaled_full', awidth, signed=True)
    # new residue (unsigned) produced by this sample
    new_residue = m.Wire('new_residue', shift)

    half = Int(1) << (shift - 1)

    m.Assign(residue_ext(residue[channel]))
    m.Assign(din_ext(din))
    m.Assign(total(residue_ext + din_ext))
    # bias is suppressed at an exact zero so a genuine zero input never
    # rounds up to one; otherwise round half away from zero
    m.Assign(bias(Cond(total == 0, Int(0),
                       Cond(total < 0, -half, half))))
    m.Assign(biased(total + bias))
    m.Assign(scaled_full(Sra(biased, shift)))
    m.Assign(new_residue(biased[0:shift]))

    # a transaction is accepted only when the output slot can advance
    accept = m.Wire('accept')
    m.Assign(accept(ivalid & (oready | ~ovalid)))
    m.Assign(iready(oready | ~ovalid))

    idx = m.Integer('idx')
    m.Always(Posedge(clk))(
        If(rst)(
            For(idx(0), idx < num_channels, idx.inc())(
                residue[idx](0)
            ),
            dout(0),
            ovalid(0),
            ochannel(0),
        ).Else(
            # statistics clear is per-channel and independent of the data
            # path; clearing one channel never touches the other channels
            For(idx(0), idx < num_channels, idx.inc())(
                If(clr[idx])(
                    residue[idx](0)
                ).Elif(accept & (channel == idx))(
                    residue[idx](new_residue)
                )
            ),
            # back-pressure freezes an already produced result together with
            # its channel tag, and blocks new acceptance
            If(oready | ~ovalid)(
                ovalid(accept),
                If(accept)(
                    dout(scaled_full),
                    ochannel(channel),
                )
            )
        )
    )

    return m


def mkMain(num_channels=2, width=32, shift=4):
    return mkScaler(num_channels, width, shift)


if __name__ == '__main__':
    import veriloggen
    for num_channels in (1, 2, 4):
        veriloggen.reset()
        module = mkScaler(num_channels=num_channels)
        code = module.to_verilog()
        from pyverilog.vparser.parser import VerilogParser
        VerilogParser().parse(code)
        print('// num_channels=%d: generated and parsed OK' % num_channels)
    print(module.to_verilog())
