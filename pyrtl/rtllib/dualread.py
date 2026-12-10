"""Two independent read ports sharing one small, latch-free table.

:class:`DualReadTable` wraps a small lookup table and exposes two read ports that
operate independently and simultaneously. Each port keeps its own request tracking,
result register, status output, and occupancy counter, so a read accepted on one port
is never reported as a read performed by the other port, even when two addresses hold
the same value.

A port moves through three states, reported by ``status``:

* :attr:`ReadPortStatus.IDLE` -- no query has been accepted yet.
* :attr:`ReadPortStatus.BUSY` -- a query was accepted this cycle and its result is not
  yet available.
* :attr:`ReadPortStatus.VALID` -- the most recently accepted query has completed;
  ``data`` holds that result until a new query is accepted.

A query is only "accepted" when the request line rises, or when a held-high request
changes address. Simply holding the request line (re-viewing the previous result) or
leaving a port idle never advances the occupancy counter and never steals a service
opportunity from the other port.
"""

from __future__ import annotations

from enum import IntEnum

import pyrtl


class ReadPortStatus(IntEnum):
    """The three states reported by :attr:`ReadPort.status`."""

    IDLE = 0
    """No query has ever been accepted by this port."""

    BUSY = 1
    """A query was accepted this cycle; its result is still in flight."""

    VALID = 2
    """The last accepted query has completed and its result is on ``data``."""


class ReadPort:
    """One independent read port of a :class:`DualReadTable`.

    :ivar pyrtl.WireVector req: 1-bit request input. A query is accepted on a rising
        edge of ``req``, or when ``req`` stays high while ``addr`` changes.
    :ivar pyrtl.WireVector addr: Address input, ``addrwidth`` bits wide.
    :ivar pyrtl.WireVector data: Result of the most recently completed accepted query,
        ``bitwidth`` bits wide. It retains its previous value while the port is idle or
        while a new query is in flight.
    :ivar pyrtl.WireVector status: 2-bit :class:`ReadPortStatus` output.
    :ivar pyrtl.WireVector accepted: 1-bit combinational output, high exactly on the
        cycle a new query is accepted by this port.
    :ivar pyrtl.Register occupancy: Counts the queries accepted by this port. It only
        increments on an accepted query, so a held request or an idle port never adds
        occupancy.
    """

    def __init__(
        self,
        addrwidth: int,
        bitwidth: int,
        counter_width: int,
        name: str,
    ):
        self.req = pyrtl.Input(1, f"{name}_req")
        self.addr = pyrtl.Input(addrwidth, f"{name}_addr")

        self.accepted = pyrtl.WireVector(1, f"{name}_accepted")
        self.status = pyrtl.Output(2, f"{name}_status")
        self.data = pyrtl.Output(bitwidth, f"{name}_data")

        self._prev_req = pyrtl.Register(1, f"{name}_prev_req")
        self._prev_addr = pyrtl.Register(addrwidth, f"{name}_prev_addr")
        self._status_reg = pyrtl.Register(2, f"{name}_status_reg")
        self._data_reg = pyrtl.Register(bitwidth, f"{name}_data_reg")
        self.occupancy = pyrtl.Register(counter_width, f"{name}_occupancy")

        self._prev_req.next <<= self.req
        self._prev_addr.next <<= self.addr


class DualReadTable:
    """A small lookup table with two fully independent read ports.

    The table is built from registers with multiplexed reads, so small instances
    synthesize to plain flip-flops and multiplexers with no latches. The two ports read
    independently: distinct addresses are both served in the same cycle, each port only
    observes its own accepted queries, and every accepted read produces a result one
    cycle later (at most two cycles of added wait relative to a raw combinational read).

    :param int bitwidth: Width of each table entry.
    :param int addrwidth: Address width; the table holds ``2 ** addrwidth`` entries.
    :param str name: Name prefix for the generated hardware.
    :param initial: Optional sequence of up to ``2 ** addrwidth`` reset values. Entries
        beyond the sequence reset to zero.
    :param int counter_width: Width of each port's occupancy counter.
    :param bool writable: If ``True``, expose a synchronous write port driven by
        ``write_req``, ``write_addr``, and ``write_data`` inputs. If ``False``, those
        names are tied to constant zero and the table is read-only.

    :ivar ReadPort port0: The first read port.
    :ivar ReadPort port1: The second read port.
    :ivar pyrtl.WireVector write_req: 1-bit write enable; an input when ``writable``,
        otherwise a constant zero.
    :ivar pyrtl.WireVector write_addr: Write address; an input when ``writable``,
        otherwise a constant zero.
    :ivar pyrtl.WireVector write_data: Write data; an input when ``writable``,
        otherwise a constant zero.
    """

    def __init__(
        self,
        bitwidth: int,
        addrwidth: int,
        name: str = "dual_read_table",
        initial: list[int] | None = None,
        counter_width: int = 16,
        writable: bool = False,
    ):
        if bitwidth <= 0:
            raise pyrtl.PyrtlError("bitwidth must be >= 1")
        if addrwidth <= 0:
            raise pyrtl.PyrtlError("addrwidth must be >= 1")
        if counter_width <= 0:
            raise pyrtl.PyrtlError("counter_width must be >= 1")

        self.bitwidth = bitwidth
        self.addrwidth = addrwidth
        self.num_entries = 1 << addrwidth
        self.name = name

        if initial is None:
            initial = []
        if len(initial) > self.num_entries:
            raise pyrtl.PyrtlError(
                f"too many initial values ({len(initial)}) for "
                f"{self.num_entries} entries"
            )

        self._entries = [
            pyrtl.Register(
                bitwidth=bitwidth,
                name=f"{name}_entry_{index}",
                reset_value=initial[index] if index < len(initial) else 0,
            )
            for index in range(self.num_entries)
        ]

        self.port0 = ReadPort(addrwidth, bitwidth, counter_width, f"{name}_port0")
        self.port1 = ReadPort(addrwidth, bitwidth, counter_width, f"{name}_port1")

        self.write_req = None
        self.write_addr = None
        self.write_data = None
        if writable:
            self.write_req = pyrtl.Input(1, f"{name}_write_req")
            self.write_addr = pyrtl.Input(addrwidth, f"{name}_write_addr")
            self.write_data = pyrtl.Input(bitwidth, f"{name}_write_data")
        else:
            self.write_req = pyrtl.Const(0, bitwidth=1, name=f"{name}_write_req")
            self.write_addr = pyrtl.Const(
                0, bitwidth=addrwidth, name=f"{name}_write_addr"
            )
            self.write_data = pyrtl.Const(
                0, bitwidth=bitwidth, name=f"{name}_write_data"
            )

        for index, entry in enumerate(self._entries):
            entry.next <<= pyrtl.select(
                self.write_req & (self.write_addr == index),
                self.write_data,
                entry,
            )

        self._build_port(self.port0)
        self._build_port(self.port1)

    def _read_table(self, addr: pyrtl.WireVector) -> pyrtl.WireVector:
        return pyrtl.mux(addr, *self._entries)

    def _build_port(self, port: ReadPort) -> None:
        rising_req = port.req & ~port._prev_req
        changed_addr = port.req & port._prev_req & (port.addr != port._prev_addr)
        port.accepted <<= rising_req | changed_addr

        read_value = self._read_table(port.addr)

        port._data_reg.next <<= pyrtl.select(
            port.accepted, read_value, port._data_reg
        )
        port._status_reg.next <<= pyrtl.mux(
            port.accepted,
            pyrtl.select(
                port._status_reg == ReadPortStatus.IDLE,
                ReadPortStatus.IDLE,
                ReadPortStatus.VALID,
            ),
            ReadPortStatus.BUSY,
        )
        port.occupancy.next <<= port.occupancy + port.accepted

        port.status <<= port._status_reg
        port.data <<= port._data_reg


def dual_read_table(
    bitwidth: int,
    addrwidth: int,
    name: str = "dual_read_table",
    initial: list[int] | None = None,
    counter_width: int = 16,
    writable: bool = False,
) -> DualReadTable:
    """Construct a :class:`DualReadTable` and return the table with its two ports.

    All arguments are forwarded to :class:`DualReadTable`; this is a convenience
    wrapper for functional construction.
    """
    return DualReadTable(
        bitwidth=bitwidth,
        addrwidth=addrwidth,
        name=name,
        initial=initial,
        counter_width=counter_width,
        writable=writable,
    )
