"""
Basic multiplexers are defined in PyRTL's core library, see:

- :func:`.select` for a multiplexer that selects between two options.

- :func:`.mux` for a multiplexer that selects between an arbitrary number of options.

- :ref:`conditional_assignment` for a more readable alternative to nested
  :func:`selects<.select>` and :func:`muxes<.mux>`.

The functions below provide more complex alternatives.
"""

import numbers
from typing import NamedTuple

import pyrtl
from pyrtl import WireVector


def prioritized_mux(
    selects: list[WireVector],
    vals: list[WireVector],
    rank: WireVector | int | None = None,
) -> WireVector:
    """Returns the value in the first wire for which its ``select`` bit is ``1``

    If none of the ``selects`` are ``1``, the last ``val`` is returned.

    .. doctest only::

        >>> import pyrtl
        >>> pyrtl.reset_working_block()

    Example::

        >>> selects = [pyrtl.Input(name=f"select{i}", bitwidth=1)
        ...            for i in range(3)]
        >>> vals = [pyrtl.Const(n) for n in range(2, 5)]
        >>> output = pyrtl.Output(name="output")

        >>> output <<= pyrtl.rtllib.muxes.prioritized_mux(selects, vals)

        >>> sim = pyrtl.Simulation()
        >>> sim.step(provided_inputs={"select0": 1, "select1": 0, "select2": 0})
        >>> sim.inspect("output")
        2

        >>> sim.step(provided_inputs={"select0": 0, "select1": 1, "select2": 0})
        >>> sim.inspect("output")
        3

        >>> sim.step(provided_inputs={"select0": 0, "select1": 0, "select2": 0})
        >>> sim.inspect("output")
        4

    :param selects: A list of :class:`WireVectors<.WireVector>` signaling whether a wire
        should be chosen.
    :param vals: Values to return when the corresponding ``select`` value is ``1``.
    :param rank: Optional zero-based rank among the asserted ``select`` bits. When
        omitted, the original highest-priority-first behavior is used. When supplied,
        the nth asserted port is selected by actual validity order rather than by
        physical position.

    :return: The selected value.
    """
    if rank is not None:
        return ranked_prioritized_mux(selects, vals, rank).value

    if len(selects) != len(vals):
        msg = "Number of select and val signals must match"
        raise pyrtl.PyrtlError(msg)
    if len(vals) == 0:
        msg = "Must have a signal to mux"
        raise pyrtl.PyrtlError(msg)
    if len(vals) == 1:
        return vals[0]
    half = len(vals) // 2
    return pyrtl.select(
        pyrtl.rtl_any(*selects[:half]),
        truecase=prioritized_mux(selects[:half], vals[:half]),
        falsecase=prioritized_mux(selects[half:], vals[half:]),
    )


RANKED_PORT_VALID = 0
"""Status code returned when a rank identifies an actually eligible port."""

RANKED_PORT_OUT_OF_RANGE = 1
"""Status code returned when the requested rank exceeds the valid port count."""


class RankedPortSelection(NamedTuple):
    """Result of selecting one port by its zero-based rank among eligible ports.

    :ivar value: The selected port label or measurement value. Invalid selections
        drive this wire to zero.
    :ivar position: The physical port index. Invalid selections drive this wire
        to zero.
    :ivar valid: One-bit indicator that the requested rank selected an eligible port.
    :ivar status: Two-bit status, either :data:`RANKED_PORT_VALID` or
        :data:`RANKED_PORT_OUT_OF_RANGE`.
    """

    value: WireVector
    position: WireVector
    valid: WireVector
    status: WireVector


def _normalized_eligible_bits(eligible):
    if isinstance(eligible, WireVector):
        if len(eligible) == 0:
            msg = "Must have at least one eligible port"
            raise pyrtl.PyrtlError(msg)
        return [eligible[index] for index in range(len(eligible))]

    bits = [pyrtl.as_wires(bit) for bit in eligible]
    if not bits:
        msg = "Must have at least one eligible port"
        raise pyrtl.PyrtlError(msg)
    for bit in bits:
        if len(bit) != 1:
            msg = "Each eligible bit must be a one-bit WireVector"
            raise pyrtl.PyrtlError(msg)
    return bits


class _RankTreeNode:
    __slots__ = ("start", "end", "count", "left", "right", "index")

    def __init__(self, start, end, count, left=None, right=None, index=None):
        self.start = start
        self.end = end
        self.count = count
        self.left = left
        self.right = right
        self.index = index


def _build_rank_tree(bits, start, end):
    if end - start == 1:
        return _RankTreeNode(start, end, bits[start], index=start)

    middle = (start + end) // 2
    left = _build_rank_tree(bits, start, middle)
    right = _build_rank_tree(bits, middle, end)
    count_width = max(1, (end - start).bit_length())
    count = (left.count + right.count).truncate(count_width)
    return _RankTreeNode(start, end, count, left, right)


class RankedPortNetwork:
    """Shared rank-count tree for a fixed number of rank queries.

    The eligibility bitmap is reduced once into a balanced count tree. Each call to
    :meth:`query` adds one rank-routing and value-selection tree, so several fixed
    query ports share the expensive bitmap reduction instead of instantiating a
    complete selector for every possible rank.
    """

    def __init__(self, eligible, values=None):
        self.eligible = _normalized_eligible_bits(eligible)
        self.port_count = len(self.eligible)
        self.position_bits = max(1, (self.port_count - 1).bit_length())

        if values is None:
            self.value_bits = self.position_bits
            self.values = [
                pyrtl.Const(index, self.position_bits)
                for index in range(self.port_count)
            ]
        else:
            value_list = list(values)
            if len(value_list) != self.port_count:
                msg = "Number of eligible bits and values must match"
                raise pyrtl.PyrtlError(msg)
            normalized_values = [pyrtl.as_wires(value) for value in value_list]
            self.value_bits = max(value.bitwidth for value in normalized_values)
            self.values = [
                pyrtl.as_wires(value, self.value_bits)
                for value in normalized_values
            ]

        self.root = _build_rank_tree(self.eligible, 0, self.port_count)

    def _query_tree(self, node, rank):
        if node.index is not None:
            rank_is_zero = rank == pyrtl.Const(0, bitwidth=len(rank))
            match = node.count & rank_is_zero
            return (
                self.values[node.index],
                pyrtl.Const(node.index, self.position_bits),
                match,
            )

        residual_rank = (rank - node.left.count).truncate(len(rank))
        go_left = rank < node.left.count
        left_value, left_position, left_match = self._query_tree(node.left, rank)
        right_value, right_position, right_match = self._query_tree(
            node.right, residual_rank
        )
        return (
            pyrtl.select(go_left, left_value, right_value),
            pyrtl.select(go_left, left_position, right_position),
            pyrtl.select(go_left, left_match, right_match),
        )

    def query(self, rank) -> RankedPortSelection:
        """Return the zero-based rank selection for the current shared bitmap."""
        rank_wire = pyrtl.as_wires(rank)
        value, position, valid = self._query_tree(self.root, rank_wire)
        status = pyrtl.select(
            valid,
            pyrtl.Const(RANKED_PORT_VALID, bitwidth=2),
            pyrtl.Const(RANKED_PORT_OUT_OF_RANGE, bitwidth=2),
        )
        return RankedPortSelection(
            value=pyrtl.select(
                valid, value, pyrtl.Const(0, bitwidth=self.value_bits)
            ),
            position=pyrtl.select(
                valid, position, pyrtl.Const(0, bitwidth=self.position_bits)
            ),
            valid=valid,
            status=status,
        )


def ranked_prioritized_mux(
    eligible: WireVector | list[WireVector],
    values: list[WireVector],
    rank: WireVector | int,
) -> RankedPortSelection:
    """Select the port at ``rank`` among the currently eligible ports.

    Rank is zero-based and follows physical port order. Empty slots and masked ports
    do not consume a rank. For example, eligibility bits at physical ports
    ``0, 4, 8, 11`` give rank ``2`` to physical port ``8``; rank ``4`` is out of
    range and reports ``valid=0``.

    .. doctest only::

        >>> import pyrtl
        >>> pyrtl.reset_working_block()
        >>> eligible = pyrtl.Input(12, "eligible")
        >>> want = pyrtl.Input(4, "want")
        >>> result = ranked_prioritized_mux(
        ...     [eligible[i] for i in range(12)],
        ...     [pyrtl.Const(i, 4) for i in range(12)],
        ...     want,
        ... )
        >>> position = pyrtl.Output(4, "position")
        >>> valid = pyrtl.Output(1, "valid")
        >>> position <<= result.position
        >>> valid <<= result.valid
        >>> sim = pyrtl.Simulation()
        >>> sim.step({"eligible": 0b100100010001, "want": 2})
        >>> sim.inspect("position"), sim.inspect("valid")
        (8, 1)
        >>> sim.step({"eligible": 0b100100010001, "want": 4})
        >>> sim.inspect("position"), sim.inspect("valid")
        (0, 0)

    :param eligible: A bitmap wire or a list of one-bit eligibility signals, ordered
        by physical port number.
    :param values: Port labels or data values, one per physical port.
    :param rank: Zero-based ordinal of the desired eligible port.

    :return: A :class:`RankedPortSelection` with selected value, physical position,
        validity, and status.
    """
    return RankedPortNetwork(eligible, values).query(rank)


ranked_mux = ranked_prioritized_mux
"""Short alias for :func:`ranked_prioritized_mux`."""


class RankedPortSnapshot:
    """Registered bitmap snapshot with a fixed bank of rank queries.

    Assert ``capture`` for one cycle to publish the current eligibility bitmap and
    optional port values into the snapshot registers. All query outputs then read the
    same published snapshot until the next capture. Changing the live bitmap after a
    capture therefore cannot alter results already associated with that snapshot.

    The count tree is shared by all ``query_count`` query ports. Hardware growth is
    proportional to the number of physical ports and the fixed query count, not to
    the number of possible rank values.
    """

    def __init__(
        self,
        port_count: int,
        query_count: int = 2,
        port_values: list[WireVector] | None = None,
        *,
        name_prefix: str = "ranked_port_snapshot",
        sequence_bits: int = 8,
    ):
        if not isinstance(port_count, int) or port_count <= 0:
            msg = "port_count must be a positive integer"
            raise pyrtl.PyrtlError(msg)
        if not isinstance(query_count, int) or query_count <= 0:
            msg = "query_count must be a positive integer"
            raise pyrtl.PyrtlError(msg)
        if sequence_bits <= 0:
            msg = "sequence_bits must be positive"
            raise pyrtl.PyrtlError(msg)

        self.port_count = port_count
        self.query_count = query_count
        self.position_bits = max(1, (port_count - 1).bit_length())
        self.rank_bits = max(1, port_count.bit_length())
        self.name_prefix = name_prefix
        self.outputs: dict[str, WireVector] = {}

        self.eligible_input = pyrtl.Input(port_count, f"{name_prefix}_eligible")
        self.capture = pyrtl.Input(1, f"{name_prefix}_capture")
        self.query_ranks = [
            pyrtl.Input(self.rank_bits, f"{name_prefix}_rank_{query_index}")
            for query_index in range(query_count)
        ]

        self.snapshot_mask = pyrtl.Register(
            port_count, f"{name_prefix}_mask_register"
        )
        self.snapshot_mask.next <<= pyrtl.select(
            self.capture, self.eligible_input, self.snapshot_mask
        )

        snapshot_values = None
        if port_values is not None:
            value_list = list(port_values)
            if len(value_list) != port_count:
                msg = "Number of port_values must match port_count"
                raise pyrtl.PyrtlError(msg)
            normalized_values = [pyrtl.as_wires(value) for value in value_list]
            self.value_bits = max(value.bitwidth for value in normalized_values)
            normalized_values = [
                pyrtl.as_wires(value, self.value_bits)
                for value in normalized_values
            ]
            live_values = pyrtl.concat_list(normalized_values)
            self.snapshot_values = pyrtl.Register(
                port_count * self.value_bits,
                f"{name_prefix}_values_register",
            )
            self.snapshot_values.next <<= pyrtl.select(
                self.capture, live_values, self.snapshot_values
            )
            snapshot_values = [
                self.snapshot_values[
                    index * self.value_bits : (index + 1) * self.value_bits
                ]
                for index in range(port_count)
            ]
        else:
            self.value_bits = self.position_bits
            self.snapshot_values = None

        self.network = RankedPortNetwork(
            [self.snapshot_mask[index] for index in range(port_count)],
            snapshot_values,
        )

        self.selection_results: list[RankedPortSelection] = []
        for query_index, rank in enumerate(self.query_ranks):
            result = self.network.query(rank)
            self.selection_results.append(result)
            self._add_output(
                f"position_{query_index}", result.position, self.position_bits
            )
            self._add_output(f"value_{query_index}", result.value, self.value_bits)
            self._add_output(f"valid_{query_index}", result.valid, 1)
            self._add_output(f"status_{query_index}", result.status, 2)
            zero_selected = result.valid & (
                result.value == pyrtl.Const(0, bitwidth=self.value_bits)
            )
            self._add_output(f"zero_value_{query_index}", zero_selected, 1)

        self.snapshot_sequence = pyrtl.Register(
            sequence_bits, f"{name_prefix}_sequence_register"
        )
        self.snapshot_sequence.next <<= pyrtl.select(
            self.capture,
            self.snapshot_sequence + 1,
            self.snapshot_sequence,
        )
        self._add_output(
            "snapshot_sequence", self.snapshot_sequence, sequence_bits
        )
        self._add_output("snapshot_mask", self.snapshot_mask, port_count)

    def _add_output(self, suffix: str, signal: WireVector, bitwidth: int) -> None:
        output = pyrtl.Output(bitwidth, f"{self.name_prefix}_{suffix}")
        output <<= signal
        self.outputs[suffix] = output


def _is_equivalent(w1, w2):
    if isinstance(w1, pyrtl.Const) & isinstance(w2, pyrtl.Const):
        return (w1.val == w2.val) & (w1.bitwidth == w2.bitwidth)
    return w1 is w2


SparseDefault = "default"
"""
A special key for :func:`sparse_mux`'s ``vals`` :class:`dict` that specifies the mux's
default value.
"""


def sparse_mux(sel: WireVector, vals: dict[int, WireVector]) -> WireVector:
    """Mux that avoids instantiating unnecessary ``mux_2s`` when possible.

    ``sparse_mux`` supports not having a full specification. Indices that are not
    specified are treated as don't-cares.

    .. doctest only::

        >>> import pyrtl
        >>> pyrtl.reset_working_block()

    Example::

        >>> select = pyrtl.Input(name="select", bitwidth=3)
        >>> vals = {2: pyrtl.Const(3),
        ...         4: pyrtl.Const(5),
        ...         pyrtl.rtllib.muxes.SparseDefault: pyrtl.Const(7)}
        >>> output = pyrtl.Output(name="output")

        >>> output <<= pyrtl.rtllib.muxes.sparse_mux(select, vals)

        >>> sim = pyrtl.Simulation()
        >>> sim.step(provided_inputs={"select": 2})
        >>> sim.inspect("output")
        3

        >>> sim.step(provided_inputs={"select": 4})
        >>> sim.inspect("output")
        5

        >>> sim.step(provided_inputs={"select": 3})
        >>> sim.inspect("output")
        7

    :param sel: Select wire, which chooses one of the mux input ``vals`` to output.
    :param vals: :class:`dict` of mux input values. If the special key
        :data:`SparseDefault` exists, it specifies the ``sparse_mux``'s default value.

    :return: The :class:`.WireVector` selected from ``vals`` by ``sel``.
    """
    max_val = 2 ** len(sel) - 1
    if SparseDefault in vals:
        default_val = vals[SparseDefault]
        del vals[SparseDefault]
        for i in range(max_val + 1):
            if i not in vals:
                vals[i] = default_val

    for key in vals:
        if not isinstance(key, numbers.Integral):
            msg = f"value {key} must be either an integer or 'default'"
            raise pyrtl.PyrtlError(msg)
        if key < 0 or key > max_val:
            msg = f"value {key} is out of range of the sel wire"
            raise pyrtl.PyrtlError(msg)

    return _sparse_mux(sel, vals)


def _sparse_mux(sel, vals):
    """Mux that avoids instantiating unnecessary mux_2s when possible.

    This mux supports not having a full specification. indices that are not specified
    are treated as Don't Cares

    :param WireVector sel: Select wire, determines what is selected on a given cycle
    :param {int: WireVector} vals: dictionary to store the values that are

    :return: WireVector that signifies the change
    """
    items = list(vals.values())
    if len(vals) <= 1:
        if len(vals) == 0:
            msg = "Needs at least one parameter for val"
            raise pyrtl.PyrtlError(msg)
        return items[0]

    if len(sel) == 1:
        try:
            false_result = vals[0]
            true_result = vals[1]
        except KeyError as exc:
            msg = (
                "Failed to retrieve values for smartmux. The length of sel might be "
                "wrong"
            )
            raise pyrtl.PyrtlError(msg) from exc
    else:
        half = 2 ** (len(sel) - 1)

        first_dict = {indx: wire for indx, wire in vals.items() if indx < half}
        second_dict = {indx - half: wire for indx, wire in vals.items() if indx >= half}
        if not first_dict:
            return sparse_mux(sel[:-1], second_dict)
        if not second_dict:
            return sparse_mux(sel[:-1], first_dict)

        false_result = sparse_mux(sel[:-1], first_dict)
        true_result = sparse_mux(sel[:-1], second_dict)
    if _is_equivalent(false_result, true_result):
        return true_result
    return pyrtl.select(sel[-1], falsecase=false_result, truecase=true_result)


class MultiSelector:
    """The MultiSelector allows you to specify multiple wire value results for a single
    select wire.

    Useful for processors, finite state machines and other places where the result of
    many wire values are determined by a common wire signal (such as a 'state' wire).

    Example::

        with muxes.MultiSelector(select, res0, res1, res2, ...) as ms:
            ms.option(val1, data0, data1, data2, ...)
            ms.option(val2, data0_2, data1_2, data2_2, ...)

    This means that when the ``select`` wire equals the ``val1`` wire the results will
    have the values in ``data0, data1, data2, ...`` (all ints are converted to wires)

    .. WARNING::

        Use :ref:`conditional_assignment` instead.
    """

    def __init__(self, signal_wire, *dest_wires):
        self._final = False
        self.dest_wires = dest_wires
        self.signal_wire = signal_wire
        self.instructions = []
        self.dest_instrs_info = {dest_w: [] for dest_w in dest_wires}

    def __enter__(self):
        """For compatibility with `with` statements, which is the recommended method of
        using a MultiSelector.
        """
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        if exc_type is None:
            self.finalize()
        else:
            print("The MultiSelector was not finalized due to uncaught exception")

    def _check_finalized(self):
        if self._final:
            msg = "Cannot change InstrConnector, already finalized"
            raise pyrtl.PyrtlError(msg)

    def option(self, select_val, *data_signals):
        self._check_finalized()
        instr = pyrtl.infer_val_and_bitwidth(
            select_val, self.signal_wire.bitwidth
        ).value
        if instr in self.instructions:
            msg = f"instruction {select_val} already exists"
            raise pyrtl.PyrtlError(msg)
        self.instructions.append(instr)
        self._add_signal(data_signals)

    def default(self, *data_signals):
        self._check_finalized()
        self.instructions.append(SparseDefault)
        self._add_signal(data_signals)

    def _add_signal(self, data_signals):
        self._check_finalized()
        if len(data_signals) != len(self.dest_wires):
            msg = (
                "Incorrect number of data_signals for instruction received "
                f"{len(data_signals)}, expected {len(self.dest_wires)}"
            )
            raise pyrtl.PyrtlError(msg)

        for dw, sig in zip(self.dest_wires, data_signals, strict=True):
            data_signal = pyrtl.as_wires(sig, dw.bitwidth)
            self.dest_instrs_info[dw].append(data_signal)

    def finalize(self):
        """Connects the wires."""
        self._check_finalized()
        self._final = True

        for dest_w, values in self.dest_instrs_info.items():
            mux_vals = dict(zip(self.instructions, values, strict=False))
            dest_w <<= sparse_mux(self.signal_wire, mux_vals)


def demux(select: WireVector) -> tuple[WireVector, ...]:
    """Demultiplexes a wire of arbitrary bitwidth.

    This effectively converts an unsigned binary value into a one-hot encoded value,
    returning each bit of the one-hot encoded value as a separate :class:`.WireVector`.

    .. doctest only::

        >>> import pyrtl
        >>> pyrtl.reset_working_block()

    Example::

        >>> input = pyrtl.Input(bitwidth=3)

        >>> outputs = pyrtl.rtllib.muxes.demux(input)
        >>> len(outputs)
        8
        >>> len(outputs[0])
        1
        >>> for i, wire in enumerate(outputs):
        ...     wire.name = f"outputs[{i}]"

        >>> sim = pyrtl.Simulation()
        >>> sim.step(provided_inputs={input.name: 5})

        >>> sim.inspect("outputs[4]")
        0
        >>> sim.inspect("outputs[5]")
        1
        >>> sim.inspect("outputs[6]")
        0

    In the example above, ``len(outputs)`` is ``8`` because ``2 ** 3 == 8``, and
    ``outputs[5]`` is ``1`` because the output index ``5`` matches the input value.

    See :func:`.binary_to_one_hot`, which performs a similar operation.

    .. WARNING::

        ``demux`` can create a very large number of ``WireVectors``. Use with
        caution.

    :param select: The value to demultiplex.

    :return: A tuple of 1-bit wires, where each wire indicates if the value of
             ``select`` equals the wire's index in the tuple. The tuple has length ``2
             ** select.bitwidth``.
    """
    if len(select) == 1:
        return _demux_2(select)

    wires = demux(select[:-1])
    sel = select[-1]
    not_select = ~sel
    zero_wires = tuple(not_select & w for w in wires)
    one_wires = tuple(sel & w for w in wires)
    return zero_wires + one_wires


def _demux_2(select):
    assert len(select) == 1
    return ~select, select
