"""Mask-aware coverage sampling line.

The circuit accepts at most one observation per cycle.  An observation creates
coverage only when ``sample_valid`` is high, its decoded address is valid, and
the corresponding bit of ``channel_mask`` is high in that same cycle.  Mask
changes are therefore not retroactively applied to earlier samples.

Each channel has two one-bit registers:

* ``coverage[i]`` is the unread snapshot for channel ``i``.  A read strobe at
  ``read_addr`` consumes that one bit at the clock edge.  If a legal sample for
  the same channel arrives in the same cycle, the new observation wins in the
  next state while the current read data still reports the old snapshot.
* ``history[i]`` is sticky since reset.  It distinguishes a consumed zero result
  from a channel that has never been observed.

``read_status`` encodes the selected channel as ``0`` for never observed,
``1`` for an unread coverage snapshot, and ``2`` for a previously observed but
already consumed snapshot.  ``all_masked`` reports the current mask
configuration independently of coverage state.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TextIO

import pyrtl

READ_NEVER_OBSERVED = 0
READ_PENDING = 1
READ_CONSUMED = 2


@dataclass(frozen=True)
class CoverageSamplerPorts:
    """All public wires and the isolated PyRTL block for a sampler."""

    num_channels: int
    address_width: int
    count_width: int
    block: pyrtl.Block
    reset: pyrtl.Input
    sample_valid: pyrtl.Input
    sample_addr: pyrtl.Input
    channel_mask: pyrtl.Input
    read_valid: pyrtl.Input
    read_addr: pyrtl.Input
    coverage: pyrtl.Output
    history: pyrtl.Output
    read_data: pyrtl.Output
    read_status: pyrtl.Output
    sample_accepted: pyrtl.Output
    masked_sample: pyrtl.Output
    all_masked: pyrtl.Output
    observation_count: pyrtl.Output
    masked_count: pyrtl.Output


@dataclass(frozen=True)
class CoverageSamplerOutputs:
    """Cycle-accurate outputs returned by :class:`CoverageSamplerModel`."""

    coverage: int
    history: int
    read_data: int
    read_status: int
    sample_accepted: int
    masked_sample: int
    all_masked: int
    observation_count: int
    masked_count: int


def build_coverage_sampler(
    num_channels: int = 8,
    *,
    address_width: int | None = None,
    count_width: int = 16,
) -> CoverageSamplerPorts:
    """Build an isolated mask-aware coverage sampler in PyRTL.

    The returned block is independent of PyRTL's global working block, which lets
    a generator build both eight- and sixteen-channel variants in one process.
    """
    if isinstance(num_channels, bool) or not isinstance(num_channels, int):
        raise TypeError("num_channels must be an integer")
    if num_channels < 2:
        raise ValueError("num_channels must be at least 2")
    if isinstance(count_width, bool) or not isinstance(count_width, int):
        raise TypeError("count_width must be an integer")
    if count_width < 1:
        raise ValueError("count_width must be at least 1")

    required_address_width = max(1, (num_channels - 1).bit_length())
    if address_width is None:
        address_width = required_address_width
    if not isinstance(address_width, int) or address_width < required_address_width:
        raise ValueError("address_width is too narrow for num_channels")

    block = pyrtl.Block()
    prefix = ""

    with pyrtl.set_working_block(block):
        reset = pyrtl.Input(1, prefix + "reset")
        sample_valid = pyrtl.Input(1, prefix + "sample_valid")
        sample_addr = pyrtl.Input(address_width, prefix + "sample_addr")
        channel_mask = pyrtl.Input(num_channels, prefix + "channel_mask")
        read_valid = pyrtl.Input(1, prefix + "read_valid")
        read_addr = pyrtl.Input(address_width, prefix + "read_addr")

        pending_registers = [
            pyrtl.Register(1, f"{prefix}pending_{channel}")
            for channel in range(num_channels)
        ]
        history_registers = [
            pyrtl.Register(1, f"{prefix}history_{channel}")
            for channel in range(num_channels)
        ]

        accepted_hits = []
        masked_hits = []
        for channel in range(num_channels):
            sample_match = sample_addr == channel
            read_match = read_addr == channel
            mask_enabled = channel_mask[channel]

            accepted_hit = sample_valid & mask_enabled & sample_match
            masked_hit = sample_valid & ~mask_enabled & sample_match
            accepted_hits.append(accepted_hit)
            masked_hits.append(masked_hit)

            read_hit = read_valid & read_match
            pending_next = (pending_registers[channel] & ~read_hit) | accepted_hit
            history_next = history_registers[channel] | accepted_hit

            pending_registers[channel].next <<= pyrtl.select(
                reset, 0, pending_next
            )
            history_registers[channel].next <<= pyrtl.select(
                reset, 0, history_next
            )

        accepted_any = pyrtl.or_all_bits(pyrtl.concat_list(accepted_hits))
        masked_any = pyrtl.or_all_bits(pyrtl.concat_list(masked_hits))

        observation_count_register = pyrtl.Register(
            count_width, prefix + "observation_count_reg"
        )
        masked_count_register = pyrtl.Register(
            count_width, prefix + "masked_count_reg"
        )
        observation_count_register.next <<= pyrtl.select(
            reset,
            0,
            observation_count_register + accepted_any,
        )
        masked_count_register.next <<= pyrtl.select(
            reset,
            0,
            masked_count_register + masked_any,
        )

        coverage = pyrtl.Output(num_channels, prefix + "coverage")
        coverage <<= pyrtl.concat_list(pending_registers)

        history = pyrtl.Output(num_channels, prefix + "history")
        history <<= pyrtl.concat_list(history_registers)

        read_pending = pyrtl.mux(
            read_addr, *pending_registers, default=pyrtl.Const(0, 1)
        )
        read_data = pyrtl.Output(1, prefix + "read_data")
        read_data <<= read_pending

        read_history = pyrtl.mux(
            read_addr, *history_registers, default=pyrtl.Const(0, 1)
        )
        read_status = pyrtl.Output(2, prefix + "read_status")
        read_status <<= pyrtl.select(
            read_pending,
            READ_PENDING,
            pyrtl.select(read_history, READ_CONSUMED, READ_NEVER_OBSERVED),
        )

        sample_accepted = pyrtl.Output(1, prefix + "sample_accepted")
        sample_accepted <<= accepted_any

        masked_sample = pyrtl.Output(1, prefix + "masked_sample")
        masked_sample <<= masked_any

        all_masked = pyrtl.Output(1, prefix + "all_masked")
        all_masked <<= channel_mask == 0

        observation_count = pyrtl.Output(count_width, prefix + "observation_count")
        observation_count <<= observation_count_register

        masked_count = pyrtl.Output(count_width, prefix + "masked_count")
        masked_count <<= masked_count_register

    return CoverageSamplerPorts(
        num_channels=num_channels,
        address_width=address_width,
        count_width=count_width,
        block=block,
        reset=reset,
        sample_valid=sample_valid,
        sample_addr=sample_addr,
        channel_mask=channel_mask,
        read_valid=read_valid,
        read_addr=read_addr,
        coverage=coverage,
        history=history,
        read_data=read_data,
        read_status=read_status,
        sample_accepted=sample_accepted,
        masked_sample=masked_sample,
        all_masked=all_masked,
        observation_count=observation_count,
        masked_count=masked_count,
    )


def write_verilog(
    ports: CoverageSamplerPorts,
    destination: str | Path | TextIO,
    *,
    module_name: str | None = None,
) -> Path | None:
    """Export a built sampler to synthesizable Verilog."""
    resolved_module_name = module_name or f"coverage_sampler_{ports.num_channels}"
    if isinstance(destination, TextIO):
        pyrtl.output_to_verilog(
            destination,
            block=ports.block,
            add_reset=False,
            module_name=resolved_module_name,
        )
        return None

    path = Path(destination)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as verilog_file:
        pyrtl.output_to_verilog(
            verilog_file,
            block=ports.block,
            add_reset=False,
            module_name=resolved_module_name,
        )
    return path


class CoverageSamplerModel:
    """Cycle-accurate reference model matching the PyRTL netlist."""

    def __init__(self, num_channels: int = 8, count_width: int = 16) -> None:
        if num_channels < 2:
            raise ValueError("num_channels must be at least 2")
        self.num_channels = num_channels
        self.count_width = count_width
        self.count_mask = (1 << count_width) - 1
        self.pending = [0] * num_channels
        self.history = [0] * num_channels
        self.observation_count = 0
        self.masked_count = 0

    def reset(self) -> None:
        self.pending = [0] * self.num_channels
        self.history = [0] * self.num_channels
        self.observation_count = 0
        self.masked_count = 0

    def step(
        self,
        *,
        reset: int = 0,
        sample_valid: int = 0,
        sample_addr: int = 0,
        channel_mask: int = 0,
        read_valid: int = 0,
        read_addr: int = 0,
    ) -> CoverageSamplerOutputs:
        """Evaluate one cycle and advance the model state.

        The returned outputs use the state at the beginning of the cycle, matching
        PyRTL's cycle simulation before register updates are applied.
        """
        read_index = int(read_addr)
        read_data = (
            self.pending[read_index] if 0 <= read_index < self.num_channels else 0
        )
        if read_data:
            read_status = READ_PENDING
        elif (
            0 <= read_index < self.num_channels and self.history[read_index]
        ):
            read_status = READ_CONSUMED
        else:
            read_status = READ_NEVER_OBSERVED

        accepted_hits = self._sample_hits(
            sample_valid, sample_addr, channel_mask, enabled=True
        )
        masked_hits = self._sample_hits(
            sample_valid, sample_addr, channel_mask, enabled=False
        )

        outputs = CoverageSamplerOutputs(
            coverage=self._bitmap(self.pending),
            history=self._bitmap(self.history),
            read_data=read_data,
            read_status=read_status,
            sample_accepted=int(any(accepted_hits)),
            masked_sample=int(any(masked_hits)),
            all_masked=int(channel_mask == 0),
            observation_count=self.observation_count,
            masked_count=self.masked_count,
        )

        if reset:
            self.reset()
            return outputs

        for channel, accepted in enumerate(accepted_hits):
            read_hit = bool(read_valid) and read_index == channel
            self.pending[channel] = (self.pending[channel] & int(not read_hit)) | int(
                accepted
            )
            self.history[channel] |= int(accepted)

        self.observation_count = (
            self.observation_count + sum(accepted_hits)
        ) & self.count_mask
        self.masked_count = (self.masked_count + sum(masked_hits)) & self.count_mask
        return outputs

    def _sample_hits(
        self,
        sample_valid: int,
        sample_addr: int,
        channel_mask: int,
        *,
        enabled: bool,
    ) -> list[int]:
        hits = []
        for channel in range(self.num_channels):
            address_match = int(sample_addr) == channel
            mask_enabled = (int(channel_mask) >> channel) & 1
            hit = int(bool(sample_valid) and address_match and mask_enabled == enabled)
            hits.append(hit)
        return hits

    @staticmethod
    def _bitmap(bits: list[int]) -> int:
        return sum(bit << index for index, bit in enumerate(bits))
