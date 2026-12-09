from migen.fhdl.structure import *
from migen.fhdl.module import Module

MODE_UNSIGNED = 0
MODE_TRUNC_TOWARD_ZERO = 1
MODE_NONNEGATIVE_REMAINDER = 2

STATUS_OK = 0
STATUS_DIVIDE_BY_ZERO = 1
STATUS_QUOTIENT_OVERFLOW = 2


class Divider(Module):
    def __init__(self, w, mode_i=None, ack_i=None):
        self.w = w
        self.start_i = Signal()
        self.dividend_i = Signal(w)
        self.divisor_i = Signal(w)
        self.ready_o = Signal()
        self.quotient_o = Signal(w)
        self.remainder_o = Signal(w)

        if mode_i is None:
            mode_i = Signal(2, reset=MODE_UNSIGNED)
        if ack_i is None:
            ack_i = Signal()
        self.mode_i = mode_i
        self.ack_i = ack_i
        self.valid_o = Signal()
        self.status_o = Signal(2, reset=STATUS_OK)
        self.error_o = Signal()
        self.divide_by_zero_o = Signal()
        self.quotient_overflow_o = Signal()
        self.result_quotient_o = Signal(w)
        self.result_remainder_o = Signal(w)
        self.busy_o = Signal()

        qr = Signal(2*w)
        counter = Signal(max=w+1)
        divisor_r = Signal(w)
        diff = Signal(w+1)
        next_qr = Signal(2*w)

        mode_r = Signal(2, reset=MODE_UNSIGNED)
        dividend_r = Signal(w)
        divisor_value_r = Signal(w)
        result_quotient_r = Signal(w)
        result_remainder_r = Signal(w)
        result_status_r = Signal(2, reset=STATUS_OK)
        result_valid_r = Signal()

        absolute_dividend = Signal(w+1)
        absolute_divisor = Signal(w+1)
        magnitude_dividend = Signal(w)
        magnitude_divisor = Signal(w)
        start_dividend = Signal(w)
        start_divisor = Signal(w)

        divisor_signed = Signal((w, True))
        divisor_signed_wide = Signal((w+1, True))
        quotient_signed = Signal((w+1, True))
        remainder_signed = Signal((w+1, True))
        euclidean_correct = Signal()
        euclidean_quotient_signed = Signal((w+1, True))
        euclidean_remainder_signed = Signal((w+1, True))
        normalized_quotient = Signal(w)
        normalized_remainder = Signal(w)
        final_quotient = Signal(w)
        final_remainder = Signal(w)
        final_status = Signal(2)

        minimum_signed = C(1 << (w-1), w)
        negative_one = C((1 << w)-1, w)

        self.comb += [
            absolute_dividend.eq(Mux(self.dividend_i[w-1],
                                      -Cat(self.dividend_i, 0),
                                      Cat(self.dividend_i, 0))),
            absolute_divisor.eq(Mux(self.divisor_i[w-1],
                                    -Cat(self.divisor_i, 0),
                                    Cat(self.divisor_i, 0))),
            magnitude_dividend.eq(absolute_dividend[:w]),
            magnitude_divisor.eq(absolute_divisor[:w]),
            start_dividend.eq(Mux(self.mode_i == MODE_UNSIGNED,
                                  self.dividend_i,
                                  magnitude_dividend)),
            start_divisor.eq(Mux(self.mode_i == MODE_UNSIGNED,
                                 self.divisor_i,
                                 magnitude_divisor)),

            self.ready_o.eq(counter == 0),
            self.busy_o.eq(counter != 0),
            diff.eq(qr[w-1:] - divisor_r),
            next_qr.eq(Mux(diff[w],
                           Cat(0, qr[:2*w-1]),
                           Cat(1, qr[:w-1], diff[:w]))),

            divisor_signed.eq(divisor_value_r),
            divisor_signed_wide.eq(divisor_signed),
            quotient_signed.eq(Mux(
                dividend_r[w-1] ^ divisor_value_r[w-1],
                -Cat(next_qr[:w], 0),
                Cat(next_qr[:w], 0))),
            remainder_signed.eq(Mux(dividend_r[w-1],
                                     -Cat(next_qr[w:], 0),
                                     Cat(next_qr[w:], 0))),
            euclidean_correct.eq(
                (mode_r == MODE_NONNEGATIVE_REMAINDER) &
                dividend_r[w-1] & (next_qr[w:] != 0)),
            euclidean_quotient_signed.eq(
                Mux(divisor_value_r[w-1],
                    quotient_signed + 1,
                    quotient_signed - 1)),
            euclidean_remainder_signed.eq(
                Mux(divisor_value_r[w-1],
                    remainder_signed - divisor_signed_wide,
                    remainder_signed + divisor_signed_wide)),
            normalized_quotient.eq(
                Mux(euclidean_correct,
                    euclidean_quotient_signed[:w],
                    quotient_signed[:w])),
            normalized_remainder.eq(
                Mux(euclidean_correct,
                    euclidean_remainder_signed[:w],
                    remainder_signed[:w])),

            final_status.eq(
                Mux(divisor_value_r == 0,
                    C(STATUS_DIVIDE_BY_ZERO, 2),
                    Mux((mode_r != MODE_UNSIGNED) &
                        (dividend_r == minimum_signed) &
                        (divisor_value_r == negative_one),
                        C(STATUS_QUOTIENT_OVERFLOW, 2),
                        C(STATUS_OK, 2)))),
            final_quotient.eq(
                Mux(final_status == STATUS_DIVIDE_BY_ZERO,
                    C(0, w),
                    Mux(final_status == STATUS_QUOTIENT_OVERFLOW,
                        next_qr[:w],
                        Mux(mode_r == MODE_UNSIGNED,
                            next_qr[:w],
                            normalized_quotient)))),
            final_remainder.eq(
                Mux(final_status == STATUS_DIVIDE_BY_ZERO,
                    C(0, w),
                    Mux(final_status == STATUS_QUOTIENT_OVERFLOW,
                        next_qr[w:],
                        Mux(mode_r == MODE_UNSIGNED,
                            next_qr[w:],
                            normalized_remainder)))),

            self.valid_o.eq(result_valid_r),
            self.status_o.eq(result_status_r),
            self.error_o.eq(result_status_r != STATUS_OK),
            self.divide_by_zero_o.eq(
                result_status_r == STATUS_DIVIDE_BY_ZERO),
            self.quotient_overflow_o.eq(
                result_status_r == STATUS_QUOTIENT_OVERFLOW),
            self.result_quotient_o.eq(result_quotient_r),
            self.result_remainder_o.eq(result_remainder_r),
            self.quotient_o.eq(
                Mux(result_valid_r, result_quotient_r, qr[:w])),
            self.remainder_o.eq(
                Mux(result_valid_r, result_remainder_r, qr[w:])),
        ]

        self.sync += [
            If(self.start_i,
                counter.eq(w),
                qr.eq(start_dividend),
                divisor_r.eq(start_divisor),
                mode_r.eq(self.mode_i),
                dividend_r.eq(self.dividend_i),
                divisor_value_r.eq(self.divisor_i),
                result_valid_r.eq(0),
            ).Elif(counter != 0,
                qr.eq(next_qr),
                counter.eq(counter - 1),
                If(counter == 1,
                    result_quotient_r.eq(final_quotient),
                    result_remainder_r.eq(final_remainder),
                    result_status_r.eq(final_status),
                    result_valid_r.eq(1),
                ),
            ).Elif(self.ack_i,
                result_valid_r.eq(0),
            ),
        ]
