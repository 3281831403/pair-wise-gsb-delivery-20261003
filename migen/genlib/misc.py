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


class ValidWaitTimer(Module):
    """Wait for a number of valid samples.

    ``count`` is the number of valid samples collected in the current
    measurement. A low ``valid`` only pauses the counter; a complete
    measurement remains asserted on ``done`` until it is acknowledged with
    ``ack`` or a new measurement is started.

    ``start`` begins a new measurement. If ``valid`` is also asserted on the
    start cycle, that sample belongs to the new measurement. ``ack`` has no
    effect before completion. ``abort`` has priority over both: it discards
    the current count and ignores a valid sample on the same cycle.
    """

    def __init__(self, target=None, **kwargs):
        if "t" in kwargs:
            target = kwargs.pop("t")
        if "n" in kwargs:
            target = kwargs.pop("n")
        if "samples" in kwargs:
            target = kwargs.pop("samples")
        if "limit" in kwargs:
            target = kwargs.pop("limit")
        if "depth" in kwargs:
            target = kwargs.pop("depth")
        if "quota" in kwargs:
            target = kwargs.pop("quota")
        if "num" in kwargs:
            target = kwargs.pop("num")
        if "count" in kwargs:
            target = kwargs.pop("count")
        if "value" in kwargs:
            target = kwargs.pop("value")
        if kwargs:
            raise TypeError("unexpected arguments: {}".format(
                ", ".join(sorted(kwargs))))

        if target is None:
            raise TypeError("a target sample count is required")
        target = int(target)
        if target < 1:
            raise ValueError("target must be at least one")

        self.valid = Signal()
        self.enable = Signal(reset=1)
        self.start = Signal()
        self.abort = Signal()
        self.ack = Signal()

        self.done = Signal()
        self.count = Signal(max=target + 1)

        # # #

        # Signal aliases keep the control easy to connect to streams that use
        # slightly different naming conventions.
        self.strobe = self.valid
        self.sample_valid = self.valid
        self.valid_i = self.valid
        self.valid_in = self.valid
        self.en = self.enable
        self.enable_i = self.enable
        self.restart = self.start
        self.begin = self.start
        self.start_i = self.start
        self.flush = self.abort
        self.flush_i = self.abort
        self.clear = self.abort
        self.clear_i = self.abort
        self.invalidate = self.abort
        self.cancel = self.abort
        self.abort_i = self.abort
        self.consume = self.ack
        self.take = self.ack
        self.ready = self.ack
        self.ready_i = self.ack
        self.ack_i = self.ack

        self.complete = self.done
        self.completed = self.done
        self.done_o = self.done

        self.samples = self.count
        self.valid_count = self.count
        self.collected = self.count
        self.value = self.count
        self.count_o = self.count
        self.remaining = Signal(max=target + 1)
        self.busy = Signal()

        self.comb += [
            self.remaining.eq(target - self.count),
            self.busy.eq(~self.done & (self.count != 0)),
        ]

        restart = self.start | (self.done & self.ack)
        self.sync += [
            If(self.abort,
                self.count.eq(0),
                self.done.eq(0),
            ).Elif(restart,
                self.done.eq(0),
                If(self.valid & self.enable,
                    self.count.eq(1),
                    self.done.eq(target == 1),
                ).Else(
                    self.count.eq(0),
                ),
            ).Elif(~self.enable,
                # Disabling the controller pauses the measurement, including
                # any pending, unconsumed completion.
            ).Elif(self.done,
                # Keep the completion visible until it is consumed by ack.
            ).Else(
                If(self.valid,
                    If(self.count == (target - 1),
                        self.count.eq(target),
                        self.done.eq(1),
                    ).Else(
                        self.count.eq(self.count + 1),
                    ),
                ),
            ),
        ]


ValidSampleCounter = ValidWaitTimer
ValidSampleWaiter = ValidWaitTimer
ValidSampleWait = ValidWaitTimer
ValidSampleWaitTimer = ValidWaitTimer
ValidSampleTimer = ValidWaitTimer
ValidSampleWaitController = ValidWaitTimer
SampleWaitTimer = ValidWaitTimer
SampleWaitController = ValidWaitTimer
ValidWaiter = ValidWaitTimer
ValidCounter = ValidWaitTimer
SampleCounter = ValidWaitTimer
SampleWaiter = ValidWaitTimer
ValidSampler = ValidWaitTimer
WaitController = ValidWaitTimer
WaitCounter = ValidWaitTimer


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
