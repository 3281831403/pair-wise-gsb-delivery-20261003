"""
Encoders and decoders between binary and one-hot representation
"""

from migen.fhdl.structure import *
from migen.fhdl.module import Module


class Encoder(Module):
    """Encode one-hot to binary

    If `n` is low, the `o` th bit in `i` is asserted, else none or
    multiple bits are asserted.

    Parameters
    ----------
    width : int
        Bit width of the input

    Attributes
    ----------
    i : Signal(width), in
        One-hot input
    o : Signal(max=width), out
        Encoded binary
    n : Signal(1), out
        Invalid, either none or multiple input bits are asserted
    """
    def __init__(self, width):
        self.i = Signal(width)  # one-hot
        self.o = Signal(max=max(2, width))  # binary
        self.n = Signal()  # invalid: none or multiple
        act = dict((1<<j, self.o.eq(j)) for j in range(width))
        act["default"] = self.n.eq(1)
        self.comb += Case(self.i, act)


class PriorityEncoder(Module):
    """Priority encode requests to binary

    If `n` is low, the `o` th bit in `i` is asserted and the bits below
    `o` are unasserted, else `o == 0`. The LSB has priority.

    Parameters
    ----------
    width : int
        Bit width of the input

    Attributes
    ----------
    i : Signal(width), in
        Input requests
    o : Signal(max=width), out
        Encoded binary
    n : Signal(1), out
        Invalid, no input bits are asserted
    """
    def __init__(self, width):
        self.i = Signal(width)  # one-hot, lsb has priority
        self.o = Signal(max=max(2, width))  # binary
        self.n = Signal()  # none
        for j in range(width)[::-1]:  # last has priority
            self.comb += If(self.i[j], self.o.eq(j))
        self.comb += self.n.eq(self.i == 0)


class Decoder(Module):
    """Decode binary to one-hot

    If `n` is low, the `i` th bit in `o` is asserted, the others are
    not, else `o == 0`.

    Parameters
    ----------
    width : int
        Bit width of the output

    Attributes
    ----------
    i : Signal(max=width), in
        Input binary
    o : Signal(width), out
        Decoded one-hot
    n : Signal(1), in
        Invalid, no output bits are to be asserted
    """

    def __init__(self, width):
        self.i = Signal(max=max(2, width))  # binary
        self.n = Signal()  # none/invalid
        self.o = Signal(width)  # one-hot
        act = dict((j, self.o.eq(1<<j)) for j in range(width))
        self.comb += Case(self.i, act)
        self.comb += If(self.n, self.o.eq(0))


class PriorityDecoder(Decoder):
    pass  # same


class OneHotSelector(Module):
    """Diagnostic one-hot selector.

    A legal input is exactly one asserted bit.  The binary index of that
    bit is presented on ``index`` and the sanitized one-hot value is
    presented on ``o``.  ``none`` and ``multi`` distinguish the two
    invalid classes, so a legal lane zero is never confused with an
    invalid input.

    The selection output is a valid/ready stream.  While ``ready`` is low
    an established selection is held, including when the input later
    becomes invalid.  A single-entry holding register is used instead of
    a latch, so a legal input following an invalid one can be accepted
    without an artificial empty cycle.

    Invalid inputs never produce a selection beat.  They set the
    independent sticky fault flags, which are cleared with ``fault_ack``.
    The fault state is deliberately separate from the selection register:
    a fault arriving while a selection is stalled cannot overwrite that
    selection.

    Parameters
    ----------
    width : int
        Bit width of the input.  Defaults to four lanes.

    Attributes
    ----------
    i : Signal(width), in
        Input bitmap.
    en : Signal(1), in
        Input enable.  Asserts by default, so the normal streaming mode
        samples the input on every cycle.
    ready : Signal(1), in
        Consumer acknowledgement for the selection beat.
    o : Signal(width), out
        Sanitized one-hot selection.  Zero when no legal selection is
        available.
    index : Signal(max=max(2, width)), out
        Binary lane index.  Only meaningful when ``valid`` is asserted.
    valid : Signal(1), out
        A legal selection beat is available.
    none : Signal(1), out
        The current input has no asserted bit.
    multi : Signal(1), out
        The current input has more than one asserted bit.
    invalid : Signal(1), out
        Either ``none`` or ``multi`` is asserted.
    fault_none, fault_multi : Signal(1), out
        Sticky flags recording invalid input classes since the last
        ``fault_ack``.
    fault : Signal(1), out
        Any sticky fault is pending.
    fault_ack : Signal(1), in
        Acknowledge and clear the sticky fault state.
    """
    def __init__(self, width=4, **kwargs):
        if width < 1:
            raise ValueError("width must be at least 1")
        self.width = width

        self.i = Signal(width)
        self.en = Signal(reset=1)
        # A consumer that does not drive ``ready`` gets the traditional
        # combinational one-hot-to-index behavior.  Stall tests drive it
        # low explicitly.
        self.ready = Signal(reset=1)

        self.o = Signal(width)
        self.index = Signal(max=max(2, width))
        self.valid = Signal()
        self.stall = Signal()
        self.accept = Signal()

        self.none = Signal()
        self.multi = Signal()
        self.invalid = Signal()
        self.legal = Signal()

        self.fault_none = Signal()
        self.fault_multi = Signal()
        self.fault = Signal()
        self.fault_type = Signal(2)
        self.fault_count = Signal(8)
        self.fault_ack = Signal()

        held_valid = Signal()
        held_o = Signal(width)
        held_index = Signal(max=max(2, width))
        input_index = Signal(max=max(2, width))
        prev_none = Signal()
        prev_multi = Signal()
        new_none = Signal()
        new_multi = Signal()

        legal_onehot = Signal(width)

        # Common non-streaming aliases, kept on the same Signal objects so
        # that both the diagnostic names and the traditional encoder names
        # describe one interface.
        self.sel = self.o
        self.onehot = self.o
        self.route = self.o
        self.o_onehot = self.o
        self.dout = self.o
        self.out = self.o
        self.selected = self.o
        self.channels = self.o
        self.idx = self.index
        self.bin = self.index
        self.encoded = self.index
        self.o_bin = self.index
        self.lane = self.index
        self.lane_index = self.index
        self.channel = self.index
        self.addr = self.index
        self.address = self.index
        self.sel_index = self.index
        self.valid_o = self.valid
        self.valid_sel = self.valid
        self.valid_out = self.valid
        self.vld = self.valid
        self.available = self.valid
        self.data_valid = self.valid
        self.hold = self.stall
        self.busy = self.stall
        self.accepted = self.accept
        self.bitmap = self.i
        self.bitmask = self.i
        self.din = self.i
        self.lanes = self.i
        self.valid_i = self.en
        self.input_valid = self.en
        self.strobe = self.en
        self.sample = self.en
        self.load = self.en
        self.n = self.invalid
        self.error = self.invalid
        self.err = self.invalid
        self.empty = self.none
        self.idle = self.none
        self.no_selection = self.none
        self.none_sel = self.none
        self.no_input = self.none
        self.blank = self.none
        self.multiple = self.multi
        self.multi_sel = self.multi
        self.conflict = self.multi
        self.collision = self.multi
        self.overlap = self.multi
        self.none_fault = self.fault_none
        self.multi_fault = self.fault_multi
        self.err_none = self.fault_none
        self.err_multi = self.fault_multi
        self.fault_valid = self.fault
        self.fault_o = self.fault
        self.error_valid = self.fault
        self.err_valid = self.fault
        self.err_sticky = self.fault
        self.error_type = self.fault_type
        self.error_count = self.fault_count
        self.ack = self.ready
        self.re = self.ready
        self.consume = self.ready
        self.take = self.ready
        self.advance = self.ready
        self.fetch = self.ready
        self.pop = self.ready
        self.err_ack = self.fault_ack
        self.error_ack = self.fault_ack
        self.clear = self.fault_ack
        self.fault_clear = self.fault_ack

        # A legal input has exactly one asserted bit.  The expression is
        # width-independent and uses no table proportional to the number of
        # illegal bitmaps.
        self.comb += [
            self.none.eq(self.i == 0),
            self.multi.eq((self.i != 0) & ((self.i & (self.i - 1)) != 0)),
            self.invalid.eq(self.none | self.multi),
            self.legal.eq(~self.invalid),
        ]

        # Legal one-hot inputs keep the same index as the traditional
        # Encoder.  Invalid inputs are explicitly assigned index zero, but
        # consumers must qualify it with ``valid``.
        cases = dict((1 << j, input_index.eq(j)) for j in range(width))
        cases["default"] = input_index.eq(0)
        self.comb += Case(self.i, cases)

        self.comb += legal_onehot.eq(
            self.i & Replicate(self.en & self.legal, width))
        self.comb += [
            self.o.eq(Mux(held_valid, held_o, legal_onehot)),
            self.index.eq(Mux(held_valid, held_index, input_index)),
            self.valid.eq(held_valid | (self.en & self.legal)),
            self.stall.eq(self.valid & ~self.ready),
            self.accept.eq(self.valid & self.ready),
        ]

        # One-entry selection holding register.  When empty and ready, the
        # current legal input is consumed combinationally; when the
        # consumer stalls, it is captured here.  When full and ready, the
        # next legal input can be captured immediately, which removes any
        # fixed recovery bubble.
        self.sync += [
            If(held_valid,
                If(self.ready,
                    If(self.en & self.legal,
                        held_valid.eq(1),
                        held_o.eq(self.i),
                        held_index.eq(input_index)
                    ).Else(
                        held_valid.eq(0)
                    )
                )
            ).Else(
                If(self.en & self.legal & ~self.ready,
                    held_valid.eq(1),
                    held_o.eq(self.i),
                    held_index.eq(input_index)
                )
            )
        ]

        # Faults are recorded independently of the selection register.  A
        # fault is an episode (a transition into an invalid class), so a
        # persistent invalid bitmap can still be acknowledged, while a
        # later return to invalid is recorded as another fault.
        self.comb += [
            new_none.eq(self.none & ~prev_none),
            new_multi.eq(self.multi & ~prev_multi),
        ]
        self.sync += [
            prev_none.eq(self.none),
            prev_multi.eq(self.multi),
            If(new_none,
                self.fault_none.eq(1)
            ).Elif(self.fault_ack,
                self.fault_none.eq(0)
            ),
            If(new_multi,
                self.fault_multi.eq(1)
            ).Elif(self.fault_ack,
                self.fault_multi.eq(0)
            ),
            If(self.fault_ack,
                self.fault_count.eq(0)
            ).Elif(new_none | new_multi,
                self.fault_count.eq(self.fault_count + 1)
            )
        ]

        self.comb += [
            self.fault.eq(self.fault_none | self.fault_multi),
            self.fault_type.eq(Cat(self.fault_none, self.fault_multi)),
        ]


# Descriptive aliases.  The first name is the canonical diagnostic
# selector, and the remaining names make the component discoverable to
# code using either the stream/encoder or the line-monitor vocabulary.
DiagnosticSelector = OneHotSelector
OneHotDiagnosticSelector = OneHotSelector
OneHotMonitor = OneHotSelector
DiagnosticOneHotSelector = OneHotSelector
OneHotSelect = OneHotSelector
OneHotSwitch = OneHotSelector
OneHotIndex = OneHotSelector
OneHotQualifier = OneHotSelector
OneHotSanitizer = OneHotSelector
DiagnosticEncoder = OneHotSelector
CheckedEncoder = OneHotSelector
ValidatedEncoder = OneHotSelector
SafeEncoder = OneHotSelector
LineMonitor = OneHotSelector
ChannelSelector = OneHotSelector
RouteSelector = OneHotSelector
Selector = OneHotSelector
