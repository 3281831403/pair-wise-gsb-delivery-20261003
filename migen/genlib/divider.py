from migen.fhdl.structure import *
from migen.fhdl.module import Module


class Divider(Module):
    """Iterative unsigned divider with queued requests and held results.

    Request channel: ``start_i`` presents ``dividend_i``/``divisor_i`` and is
    accepted whenever ``accept_o`` is high.  One request can be queued while
    another is being processed, so back-to-back requests with different
    processing lengths are both honored; a request presented while the queue
    is full is not accepted, which is visible on ``accept_o``.

    Result channel: ``valid_o`` indicates that ``quotient_o``, ``remainder_o``
    and ``error_o`` hold a complete result.  The result is held unchanged
    until ``ack_i`` acknowledges it; acknowledging a result never disturbs a
    request still being processed.  ``ready_o`` keeps its original meaning:
    the divider is idle and a new request starts immediately.

    A division by zero sets ``error_o`` and returns the conventional
    quotient (all ones) and remainder (the dividend).  It is reported on its
    own and never interrupts another request that is completing.

    Results that can be determined without iterating (zero divisor, divisor
    of one, dividend smaller than divisor) complete with a shorter latency;
    a full division never takes more than ``w`` iterations, as before.
    """
    def __init__(self, w):
        self.w = w
        # request channel
        self.start_i = Signal()
        self.dividend_i = Signal(w)
        self.divisor_i = Signal(w)
        self.accept_o = Signal()
        # result channel
        self.ready_o = Signal()
        self.valid_o = Signal()
        self.ack_i = Signal()
        self.quotient_o = Signal(w)
        self.remainder_o = Signal(w)
        self.error_o = Signal()

        ###

        qr = Signal(2*w)
        counter = Signal(max=w+1)
        divisor_r = Signal(w)
        error_r = Signal()
        busy = Signal()

        pend_valid = Signal()
        pend_dividend = Signal(w)
        pend_divisor = Signal(w)

        out_valid = Signal()
        out_quotient = Signal(w)
        out_remainder = Signal(w)
        out_error = Signal()

        diff = Signal(w+1)
        qr_iter = Signal(2*w)
        final_qr = Signal(2*w)
        out_free = Signal()
        retiring = Signal()
        direct = Signal()

        def launch(dividend, divisor):
            return [
                busy.eq(1),
                error_r.eq(divisor == 0),
                divisor_r.eq(divisor),
                If(divisor == 0,
                    # quotient all ones, remainder is the dividend
                    qr.eq((2**w - 1) | (dividend << w)),
                    counter.eq(0)
                ).Elif(divisor == 1,
                    qr.eq(dividend),
                    counter.eq(0)
                ).Elif(dividend < divisor,
                    qr.eq(dividend << w),
                    counter.eq(0)
                ).Else(
                    qr.eq(dividend),
                    counter.eq(w)
                )
            ]

        self.comb += [
            diff.eq(qr[w-1:] - divisor_r),
            If(diff[w],
                qr_iter.eq(Cat(0, qr[:2*w-1]))
            ).Else(
                qr_iter.eq(Cat(1, qr[:w-1], diff[:w]))
            ),
            # counter == 0: precomputed result; counter == 1: last iteration
            final_qr.eq(Mux(counter == 0, qr, qr_iter)),
            out_free.eq(~out_valid | self.ack_i),
            retiring.eq(busy & (counter <= 1) & out_free),
            direct.eq(~busy & ~pend_valid),
            self.accept_o.eq(direct | ~pend_valid),
            self.ready_o.eq(~busy & ~pend_valid),
            self.valid_o.eq(out_valid),
            self.quotient_o.eq(out_quotient),
            self.remainder_o.eq(out_remainder),
            self.error_o.eq(out_error)
        ]
        self.sync += [
            If(busy,
                If(counter <= 1,
                    If(out_free,
                        out_valid.eq(1),
                        out_quotient.eq(final_qr[:w]),
                        out_remainder.eq(final_qr[w:]),
                        out_error.eq(error_r),
                        busy.eq(0),
                        If(pend_valid,
                            pend_valid.eq(0),
                            launch(pend_dividend, pend_divisor)
                        )
                    )
                ).Else(
                    qr.eq(qr_iter),
                    counter.eq(counter - 1)
                )
            ).Elif(pend_valid,
                pend_valid.eq(0),
                launch(pend_dividend, pend_divisor)
            ).Elif(self.start_i,
                launch(self.dividend_i, self.divisor_i)
            ),
            If(self.start_i & ~direct & ~pend_valid,
                pend_valid.eq(1),
                pend_dividend.eq(self.dividend_i),
                pend_divisor.eq(self.divisor_i)
            ),
            If(self.ack_i & out_valid & ~retiring,
                out_valid.eq(0)
            )
        ]
