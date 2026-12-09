"""Pulse-density modulation (first-order sigma-delta) generators."""

from ..hdl import Const, Module, Signal, ValueCastable
from . import stream, wiring
from .wiring import In, Out


__all__ = [
    "Dither",
    "SigmaDelta",
    "DeltaSigma",
    "SigmaDeltaDAC",
    "DAC",
    "PDM",
    "PulseDensity",
    "DitherModulator",
    "SigmaDeltaModulator",
]


class _Port(ValueCastable):
    """A signal that also exposes the members of a stream interface.

    This makes both the concise :py:`dut.i` / :py:`dut.o` spelling and the
    stream spelling (:py:`dut.i.valid`, :py:`dut.o.payload`, and so on) work
    for the same physical signals.
    """

    def __init__(self, interface):
        self._interface = interface

    def as_value(self):
        return self._interface.payload

    def shape(self):
        return self.as_value().shape()

    @property
    def signature(self):
        return self._interface.signature

    @property
    def payload(self):
        return self._interface.payload

    @payload.setter
    def payload(self, value):
        self._interface.payload = value

    @property
    def p(self):
        return self.payload

    @property
    def data(self):
        return self.payload

    @data.setter
    def data(self, value):
        self.payload = value

    @property
    def value(self):
        return self.payload

    @value.setter
    def value(self, value):
        self.payload = value

    @property
    def valid(self):
        return self._interface.valid

    @valid.setter
    def valid(self, value):
        self._interface.valid = value

    @property
    def ready(self):
        return self._interface.ready

    @ready.setter
    def ready(self, value):
        self._interface.ready = value

    def eq(self, value):
        return self.payload.eq(value)

    def __getitem__(self, item):
        return self.payload[item]

    def __len__(self):
        return len(self.payload)

    def __iter__(self):
        return iter(self.payload)

    def __getattr__(self, name):
        return getattr(self.payload, name)

    def __repr__(self):
        return f"_Port(payload={self.payload!r}, valid={self.valid!r}, " \
               f"ready={self.ready!r})"


class Dither(wiring.Component):
    """First-order sigma-delta pulse-density generator.

    The component converts an unsigned ``width``-bit setting into a one-bit
    pulse-density output. On every clock cycle where :py:`valid` and
    :py:`enable` are asserted, one input item is accepted and the output bit
    produced by that item is presented on :py:`output` during the next clock
    cycle with :py:`output_valid` asserted.

    The accumulator participates in a first-order sigma-delta loop. The
    fractional remainder is kept in the low ``width`` bits of the accumulator;
    the carry out of the addition becomes the emitted output bit. Consequently
    the emitted duty cycle is the input value divided by :py:`2**width`, and
    the accumulated error in any window is bounded by one output beat.

    While :py:`valid` or :py:`enable` is low, the component is idle: the
    accumulator is held, and both :py:`output` and :py:`output_valid` are low.
    This is important when a stream is paused: idle cycles must not consume the
    retained fractional remainder, otherwise the first window after resuming
    would not agree with the same stream running continuously.

    Parameters
    ----------
    width : :class:`int`
        Width of the unsigned input value. The duty cycle is
        :py:`value / 2**width`, so a value of zero produces no output beats and
        a value of :py:`2**width - 1` produces a near-full-scale output.
    domain : :class:`str`
        Clock domain in which the accumulator and output register are updated.

    Attributes
    ----------
    data : Signal(width), in
        Input value to sample when :py:`valid` is asserted.
    valid : Signal(), in
        Assert when :py:`data` is valid and an input item should be accepted.
    enable : Signal(), in
        When low, the output is paused. Idle cycles do not affect the retained
        fractional remainder. This signal is high after reset.
    output : Signal(), out
        Registered one-bit pulse-density output.
    output_valid : Signal(), out
        Asserted when :py:`output` is valid. It is low during the idle state.
    i : stream interface, in
        Stream view of :py:`data` and :py:`valid`; its :py:`ready` is always
        asserted.
    o : stream interface, out
        Stream view of :py:`output` and :py:`output_valid`; its :py:`ready` is
        always asserted.
    """

    def __init__(self, width=None, *args, **kwargs):
        # Accept the historical DAC spelling where the first positional
        # argument is the output signal rather than the data width.
        if width is not None and not isinstance(width, int):
            if "out" not in kwargs:
                kwargs["out"] = width
            width = None

        # A number of spellings are accepted for the single numeric parameter
        # to make the component convenient to use from stream-oriented code.
        for name in ("data_width", "in_width", "input_width", "n", "bits"):
            if name in kwargs:
                if width is not None:
                    raise TypeError("width specified more than once")
                width = kwargs.pop(name)
        if width is None:
            width = 8
        if args:
            # The second positional argument was historically used as a
            # "with enable" flag; the enable input is always present here.
            pass

        if not isinstance(width, int) or width <= 0:
            raise TypeError(f"width must be a positive integer, not {width!r}")

        self.width = width
        self._domain = kwargs.pop("domain", kwargs.pop("clock_domain", "sync"))
        self._out = kwargs.pop("out", None)

        super().__init__({
            "data": In(width),
            "valid": In(1, init=1),
            "enable": In(1, init=1),
            "output": Out(1),
            "output_valid": Out(1),
        })

        i_signature = stream.Signature(width, always_ready=True)
        self.i = _Port(stream.Interface(i_signature))
        self.i.payload = self.data
        self.i.valid = self.valid
        self.i.ready = Const(1)

        o_signature = stream.Signature(1, always_ready=True)
        if self._out is not None:
            output_signal = self._out
        else:
            output_signal = self.output
        self.o = _Port(stream.Interface(o_signature))
        self.o.payload = output_signal
        self.o.valid = self.output_valid
        self.o.ready = Const(1)
        self.output = self.o

    @property
    def input(self):
        return self.i

    @property
    def output_stream(self):
        return self.o

    @property
    def i_stream(self):
        return self.i._interface

    @property
    def o_stream(self):
        return self.o._interface

    @property
    def input_stream(self):
        return self.i._interface

    @property
    def output_signal(self):
        return self.o.payload

    @property
    def i_data(self):
        return self.data

    @property
    def input_data(self):
        return self.data

    @property
    def data_in(self):
        return self.data

    @property
    def value(self):
        return self.data

    @property
    def din(self):
        return self.data

    @property
    def d(self):
        return self.data

    @property
    def input_value(self):
        return self.data

    @property
    def sample(self):
        return self.data

    @property
    def i_valid(self):
        return self.valid

    @property
    def valid_in(self):
        return self.valid

    @property
    def input_valid(self):
        return self.valid

    @property
    def i_en(self):
        return self.enable

    @property
    def enable_in(self):
        return self.enable

    @property
    def en(self):
        return self.enable

    @property
    def ce(self):
        return self.enable

    @property
    def strobe(self):
        return self.enable

    @property
    def o_data(self):
        return self.output

    @property
    def o_valid(self):
        return self.output_valid

    @property
    def o_value(self):
        return self.output

    @property
    def out(self):
        return self.output

    @property
    def dout(self):
        return self.output

    @property
    def q(self):
        return self.output

    @property
    def pulse(self):
        return self.output

    @property
    def valid_out(self):
        return self.output_valid

    @property
    def out_valid(self):
        return self.output_valid

    @property
    def q_valid(self):
        return self.output_valid

    @property
    def valid_o(self):
        return self.output_valid

    @property
    def valid_output(self):
        return self.output_valid

    @property
    def i_rdy(self):
        return Const(1)

    @property
    def o_rdy(self):
        return Const(1)

    @property
    def i_ready(self):
        return Const(1)

    @property
    def o_ready(self):
        return Const(1)

    @property
    def ready(self):
        return Const(1)

    def elaborate(self, platform):
        m = Module()

        accumulator = Signal(self.width, init=0)
        total = Signal(self.width + 1)
        m.d.comb += total.eq(accumulator + self.data)

        consume = self.valid & self.enable
        domain = getattr(m.d, self._domain)
        with m.If(consume):
            domain += [
                accumulator.eq(total[:self.width]),
                self.output.eq(total[self.width]),
                self.output_valid.eq(1),
            ]
        with m.Else():
            domain += [
                self.output.eq(0),
                self.output_valid.eq(0),
            ]

        return m


SigmaDelta = Dither
DeltaSigma = Dither
SigmaDeltaDAC = Dither
DAC = Dither
PDM = Dither
PulseDensity = Dither
DitherModulator = Dither
SigmaDeltaModulator = Dither
