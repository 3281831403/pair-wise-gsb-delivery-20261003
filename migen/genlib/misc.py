from migen.fhdl.structure import *
from migen.fhdl.module import Module
from migen.fhdl.bitcontainer import bits_for


def split(v, *counts):
    r = []
    offset = 0
    for n in counts:
        if n != 0:
            r.append(v[offset:offset+n])
        else:
            r.append(None)
        offset += n
    return tuple(r)


def displacer(signal, shift, output, n=None, reverse=False):
    if shift is None:
        return output.eq(signal)
    if n is None:
        n = 2**len(shift)
    w = len(signal)
    if reverse:
        r = reversed(range(n))
    else:
        r = range(n)
    l = [Replicate(shift == i, w) & signal for i in r]
    return output.eq(Cat(*l))


def chooser(signal, shift, output, n=None, reverse=False):
    if shift is None:
        return output.eq(signal)
    if n is None:
        n = 2**len(shift)
    w = len(output)
    cases = {}
    for i in range(n):
        if reverse:
            s = n - i - 1
        else:
            s = i
        cases[i] = [output.eq(signal[s*w:(s+1)*w])]
    return Case(shift, cases).makedefault()


def timeline(trigger, events):
    lastevent = max([e[0] for e in events])
    counter = Signal(max=lastevent+1)

    counterlogic = If(counter != 0,
        counter.eq(counter + 1)
    ).Elif(trigger,
        counter.eq(1)
    )
    # insert counter reset if it doesn't naturally overflow
    # (test if lastevent+1 is a power of 2)
    if (lastevent & (lastevent + 1)) != 0:
        counterlogic = If(counter == lastevent,
            counter.eq(0)
        ).Else(
            counterlogic
        )

    def get_cond(e):
        if e[0] == 0:
            return trigger & (counter == 0)
        else:
            return counter == e[0]
    sync = [If(get_cond(e), *e[1]) for e in events]
    sync.append(counterlogic)
    return sync


class WaitTimer(Module):
    def __init__(self, t):
        self.wait = Signal()
        self.done = Signal()

        # # #

        count = Signal(bits_for(t), reset=t)
        self.comb += self.done.eq(count == 0)
        self.sync += \
            If(self.wait,
                If(~self.done, count.eq(count - 1))
            ).Else(count.eq(count.reset))


class BitSlip(Module):
    def __init__(self, dw):
        self.i = Signal(dw)
        self.o = Signal(dw)
        self.value = Signal(max=dw)

        # # #

        r = Signal(2*dw)
        self.sync += r.eq(Cat(r[dw:], self.i))
        cases = {}
        for i in range(dw):
            cases[i] = self.o.eq(r[i:dw+i])
        self.sync += Case(self.value, cases)


class RelockBitSlip(Module):
    """Bit-slip aligner with generation-safe relock boundaries.

    ``i`` receives one ``dw``-bit collector word per clock.  ``position`` is
    the shift currently used by ``o``.  A pulse on ``request`` with
    ``request_position`` requests a new lock; the request passes through a
    fixed two-stage pipeline so its first emitted word uses only the pair of
    collector words belonging to that lock.  ``first`` marks that word and
    ``first_data`` holds it.  Back-to-back requests are shifted through the
    same fixed-depth pipeline and produce consecutive boundaries without a
    request queue or per-position history.

    With ``request`` low and ``reset_position=p``, ``o`` is cycle-identical
    to :class:`BitSlip` driven at shift ``p``.
    """
    def __init__(self, dw, reset_position=0):
        if not isinstance(dw, int) or dw <= 0:
            raise ValueError("data width must be a positive integer")
        if not 0 <= reset_position < dw:
            raise ValueError("reset position must be in [0, data_width)")

        self.dw = dw
        self.i = Signal(dw)
        self.o = Signal(dw)
        position_width = max(1, bits_for(dw - 1))
        self.position = Signal(position_width, reset=reset_position)
        self.request = Signal()
        self.request_position = Signal(position_width)
        self.valid = Signal(reset=1)
        self.first = Signal()
        self.first_data = Signal(dw)
        self.busy = Signal()

        # # #

        history = Signal(2*dw)
        boot = Signal(reset=1)
        request_stage1 = Signal()
        request_stage2 = Signal()
        position_stage1 = Signal(position_width)
        position_stage2 = Signal(position_width)

        commit_request = request_stage2
        output_position = Mux(commit_request,
                              position_stage2, self.position)
        first_pulse = boot | commit_request

        alignment_cases = {}
        for shift in range(dw):
            aligned_word = history[shift:shift + dw]
            alignment_cases[shift] = [
                self.o.eq(aligned_word),
                If(first_pulse, self.first_data.eq(aligned_word)),
            ]
        alignment_cases["default"] = [
            self.o.eq(history[0:dw]),
            If(first_pulse, self.first_data.eq(history[0:dw])),
        ]
        self.sync += Case(output_position, alignment_cases)
        self.comb += self.busy.eq(request_stage1 | request_stage2)

        self.sync += [
            boot.eq(0),
            history.eq(Cat(history[dw:], self.i)),
            self.valid.eq(1),
            self.first.eq(first_pulse),
            If(commit_request, self.position.eq(position_stage2)),
            request_stage1.eq(self.request),
            request_stage2.eq(request_stage1),
            position_stage1.eq(self.request_position),
            position_stage2.eq(position_stage1),
        ]


SafeBitSlip = RelockBitSlip
GuardedBitSlip = RelockBitSlip
RealigningBitSlip = RelockBitSlip
