"""Semantic analysis for multiple conditional writes.

PyRTL's conditional-assignment framework deliberately gives ordered branches
a priority interpretation.  The historical conflict check only recognizes two
predicates as disjoint when the *same* predicate object appears with opposite
polarities.  That is fast and exact for a lexical if/elif chain, but it cannot
prove that two independently written conditions are disjoint when they are
expressed as different comparisons over a shared mode or marker word.

This module evaluates the combinational predicate cone of each write with a
small ordered binary decision diagram.  A satisfying assignment for the
conjunction of two or more write conditions is a replayable witness.  If the
BDD is zero, the writes are provably mutually exclusive.  The analyzer has no
third-party solver dependency and never modifies the generated circuit.
"""

from __future__ import annotations

import dataclasses
import inspect
import os
import time
from collections.abc import Mapping, Sequence
from typing import Any, NamedTuple

from pyrtl.pyrtlexceptions import PyrtlError
from pyrtl.wire import Const, Input, Register, WireVector


PACKAGE_DIR = os.path.dirname(os.path.abspath(__file__))


STATUS_EXCLUSIVE = "exclusive"
STATUS_CONFLICT = "conflict"
STATUS_UNKNOWN = "unknown"


class WriteConflictError(PyrtlError):
    """Raised when two or more independent writes can be active together."""

    def __init__(
        self,
        message: str,
        report: WriteConflictReport | None = None,
        finding: ConflictFinding | None = None,
    ):
        super().__init__(message)
        self.report = report
        if finding is not None:
            self.finding = finding
        elif report is not None and report.findings:
            self.finding = report.findings[0]
        else:
            self.finding = None

    @property
    def counterexample(self) -> Counterexample | None:
        return self.finding.counterexample if self.finding is not None else None

    @property
    def locations(self) -> tuple[SourceLocation, ...]:
        return self.finding.locations if self.finding is not None else ()


@dataclasses.dataclass(frozen=True)
class SourceLocation:
    """A source location associated with a write declaration."""

    filename: str = "<unknown>"
    lineno: int = 0
    function: str = ""
    line: str = ""

    def __str__(self) -> str:
        if self.lineno:
            return f"{self.filename}:{self.lineno}"
        return self.filename

    def to_dict(self) -> dict[str, Any]:
        return dataclasses.asdict(self)


@dataclasses.dataclass(frozen=True)
class Counterexample:
    """A concrete assignment which makes one overlapping group active."""

    inputs: dict[str, int] = dataclasses.field(default_factory=dict)
    registers: dict[str, int] = dataclasses.field(default_factory=dict)
    memory_values: dict[str, dict[int, int]] = dataclasses.field(default_factory=dict)
    condition_values: dict[str, int] = dataclasses.field(default_factory=dict)
    address_values: dict[str, int] = dataclasses.field(default_factory=dict)
    verified: bool = False

    def replay_inputs(self) -> dict[str, int]:
        """Return inputs suitable for :meth:`pyrtl.Simulation.step`."""
        return dict(self.inputs)

    def replay(self, block: Any = None):
        """Create and step a :class:`~pyrtl.Simulation` at this witness."""
        from pyrtl.simulation import Simulation

        register_map: dict[Register, int] = {}
        memory_map: dict[Any, dict[int, int]] = {}
        if block is None:
            from pyrtl.core import working_block

            block = working_block()
        for name, value in self.registers.items():
            wire = block.wirevector_by_name.get(name)
            if isinstance(wire, Register):
                register_map[wire] = value
        for mem_name, values in self.memory_values.items():
            mem = block.memblock_by_name.get(mem_name)
            if mem is not None:
                memory_map[mem] = dict(values)
        simulation = Simulation(
            register_value_map=register_map,
            memory_value_map=memory_map,
            block=block,
            tracer=None,
        )
        provided_inputs = self.replay_inputs()
        # Witnesses only name variables in the analyzed cone.  Other primary
        # inputs in the same block are irrelevant and can safely be zero.
        for input_wire in block.wirevector_subset(Input):
            provided_inputs.setdefault(input_wire.name, 0)
        simulation.step(provided_inputs)
        return simulation

    def to_dict(self) -> dict[str, Any]:
        return dataclasses.asdict(self)


@dataclasses.dataclass
class WriteCandidate:
    """One conditional write request participating in an overlap analysis."""

    condition: WireVector | Sequence[WireVector]
    target: Any = None
    address: WireVector | None = None
    data: Any = None
    name: str = ""
    location: SourceLocation | None = None
    metadata: dict[str, Any] = dataclasses.field(default_factory=dict)

    def condition_wires(self) -> list[WireVector]:
        if isinstance(self.condition, WireVector):
            return [self.condition]
        return list(self.condition)

    def display_name(self) -> str:
        if self.name:
            return self.name
        if self.target is not None and hasattr(self.target, "name"):
            return str(self.target.name)
        return "write"


@dataclasses.dataclass
class ConflictFinding:
    """One satisfiable intersection of two or more write candidates."""

    indices: tuple[int, ...]
    kind: str
    counterexample: Counterexample
    candidates: list[WriteCandidate]
    target: Any = None
    note: str = ""

    @property
    def locations(self) -> tuple[SourceLocation, ...]:
        return tuple(
            candidate.location or SourceLocation()
            for candidate in self.candidates
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "indices": list(self.indices),
            "kind": self.kind,
            "target": getattr(self.target, "name", repr(self.target)),
            "note": self.note,
            "counterexample": self.counterexample.to_dict(),
            "locations": [location.to_dict() for location in self.locations],
            "names": [candidate.display_name() for candidate in self.candidates],
        }


@dataclasses.dataclass
class WriteConflictReport:
    """Result of analyzing a collection of write candidates."""

    candidates: list[WriteCandidate]
    findings: list[ConflictFinding] = dataclasses.field(default_factory=list)
    unreachable_indices: list[int] = dataclasses.field(default_factory=list)
    unknown_indices: list[int] = dataclasses.field(default_factory=list)
    notes: list[str] = dataclasses.field(default_factory=list)
    status: str = STATUS_EXCLUSIVE
    engine: str = "bdd"
    elapsed_seconds: float = 0.0

    @property
    def has_conflict(self) -> bool:
        return bool(self.findings)

    @property
    def conflict(self) -> ConflictFinding | None:
        return self.findings[0] if self.findings else None

    def raise_if_conflict(self) -> WriteConflictReport:
        if self.findings:
            finding = self.findings[0]
            locations = ", ".join(str(location) for location in finding.locations)
            witness = finding.counterexample
            inputs = ", ".join(
                f"{name}={value}" for name, value in witness.inputs.items()
            )
            msg = (
                "conflicting write conditions: candidates "
                f"{list(finding.indices)} ({locations}) can both be active"
            )
            if inputs:
                msg += f" for inputs {{{inputs}}}"
            msg += ". Replay the returned counterexample or inspect ConflictFinding."
            raise WriteConflictError(msg, report=self, finding=finding)
        return self

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "engine": self.engine,
            "elapsed_seconds": self.elapsed_seconds,
            "unreachable_indices": self.unreachable_indices,
            "unknown_indices": self.unknown_indices,
            "notes": self.notes,
            "candidates": [
                {
                    "index": index,
                    "name": candidate.display_name(),
                    "target": getattr(candidate.target, "name", repr(candidate.target)),
                    "location": (candidate.location or SourceLocation()).to_dict(),
                }
                for index, candidate in enumerate(self.candidates)
            ],
            "findings": [finding.to_dict() for finding in self.findings],
        }


def capture_source_location(skip_pyrtl_frames: bool = True) -> SourceLocation:
    """Capture the first user frame calling into PyRTL."""
    frame = inspect.currentframe()
    try:
        while frame is not None:
            filename = frame.f_code.co_filename
            is_pyrtl = os.path.abspath(filename).startswith(PACKAGE_DIR + os.sep)
            if not (skip_pyrtl_frames and is_pyrtl):
                info = inspect.getframeinfo(frame)
                code_line = ""
                if info.code_context:
                    code_line = "".join(info.code_context).strip()
                return SourceLocation(
                    filename=filename,
                    lineno=info.lineno,
                    function=frame.f_code.co_name,
                    line=code_line,
                )
            frame = frame.f_back
    finally:
        del frame
    return SourceLocation()


class _AnalysisLimit(Exception):
    pass


class _UnsupportedNet(Exception):
    def __init__(self, op: str):
        super().__init__(f"unsupported predicate net operation {op!r}")
        self.op = op


class _BDDNode(NamedTuple):
    var: int
    low: int
    high: int


class BDDEngine:
    """A compact reduced ordered BDD with memoized if-then-else."""

    ZERO = 0
    ONE = 1
    _INFINITY = 10**18

    def __init__(self, node_limit: int = 300_000):
        self.nodes: list[_BDDNode] = [
            _BDDNode(-1, 0, 0),
            _BDDNode(-1, 1, 1),
        ]
        self.unique: dict[tuple[int, int, int], int] = {}
        self.ite_cache: dict[tuple[int, int, int], int] = {}
        self.var_count = 0
        self.node_limit = node_limit

    def variable(self) -> int:
        variable = self.var_count
        self.var_count += 1
        return self._make(variable, self.ZERO, self.ONE)

    def _make(self, variable: int, low: int, high: int) -> int:
        if low == high:
            return low
        key = (variable, low, high)
        existing = self.unique.get(key)
        if existing is not None:
            return existing
        node_id = len(self.nodes)
        if node_id > self.node_limit:
            raise _AnalysisLimit(f"BDD node limit {self.node_limit} exceeded")
        self.nodes.append(_BDDNode(variable, low, high))
        self.unique[key] = node_id
        return node_id

    @staticmethod
    def _variable(node: int, nodes: list[_BDDNode]) -> int:
        if node <= 1:
            return BDDEngine._INFINITY
        return nodes[node].var

    def _cofactor(self, node: int, variable: int, value: bool) -> int:
        if node <= 1:
            return node
        node_data = self.nodes[node]
        if node_data.var == variable:
            return node_data.high if value else node_data.low
        return node

    def ite(self, condition: int, true_case: int, false_case: int) -> int:
        if condition == self.ONE:
            return true_case
        if condition == self.ZERO:
            return false_case
        if true_case == false_case:
            return true_case
        key = (condition, true_case, false_case)
        cached = self.ite_cache.get(key)
        if cached is not None:
            return cached

        top = min(
            self._variable(condition, self.nodes),
            self._variable(true_case, self.nodes),
            self._variable(false_case, self.nodes),
        )
        condition_low = self._cofactor(condition, top, False)
        condition_high = self._cofactor(condition, top, True)
        true_low = self._cofactor(true_case, top, False)
        true_high = self._cofactor(true_case, top, True)
        false_low = self._cofactor(false_case, top, False)
        false_high = self._cofactor(false_case, top, True)

        low = self.ite(condition_low, true_low, false_low)
        high = self.ite(condition_high, true_high, false_high)
        result = self._make(top, low, high)
        self.ite_cache[key] = result
        return result

    def and_(self, left: int, right: int) -> int:
        return self.ite(left, right, self.ZERO)

    def or_(self, left: int, right: int) -> int:
        return self.ite(left, self.ONE, right)

    def not_(self, value: int) -> int:
        return self.ite(value, self.ZERO, self.ONE)

    def xor(self, left: int, right: int) -> int:
        return self.ite(left, self.not_(right), right)

    def equivalence(self, left: int, right: int) -> int:
        return self.not_(self.xor(left, right))

    def witness(self, node: int) -> dict[int, bool]:
        cache: dict[int, tuple[tuple[int, bool], ...] | None] = {}

        def search(current: int) -> tuple[tuple[int, bool], ...] | None:
            if current == self.ZERO:
                return None
            if current == self.ONE:
                return ()
            if current in cache:
                return cache[current]
            data = self.nodes[current]
            high_witness = search(data.high)
            if high_witness is not None:
                result = ((data.var, True),) + high_witness
                cache[current] = result
                return result
            low_witness = search(data.low)
            if low_witness is not None:
                result = ((data.var, False),) + low_witness
                cache[current] = result
                return result
            cache[current] = None
            return None

        result = search(node)
        if result is None:
            return {}
        return dict(result)


@dataclasses.dataclass(frozen=True)
class _RootBit:
    kind: str
    wire: WireVector
    bit: int
    read_net: Any = None


class SymbolicConditionEvaluator:
    """Evaluate PyRTL combinational cones as vectors of BDD functions."""

    def __init__(self, engine: BDDEngine | None = None, node_limit: int = 300_000):
        self.engine = engine or BDDEngine(node_limit=node_limit)
        self.vector_cache: dict[WireVector, tuple[int, ...]] = {}
        self.root_bits: dict[int, _RootBit] = {}
        self.net_maps: dict[Any, dict[WireVector, Any]] = {}
        self.net_counts: dict[Any, int] = {}

    def _driver_net(self, wire: WireVector) -> Any:
        block = getattr(wire, "_block", None)
        if block is None:
            from pyrtl.core import working_block

            block = working_block()
        net_map = self.net_maps.get(block)
        if net_map is None or self.net_counts.get(block) != len(block.logic):
            net_map = {}
            for net in block.logic:
                for dest in net.dests:
                    net_map[dest] = net
            self.net_maps[block] = net_map
            self.net_counts[block] = len(block.logic)
        return net_map.get(wire)

    def conjunction(self, wires: Sequence[WireVector]) -> int:
        result = self.engine.ONE
        for wire in wires:
            bits = self.eval_wire(wire)
            if len(bits) != 1:
                msg = (
                    "write condition must be one bit, got "
                    f"{wire.name}/{wire.bitwidth}"
                )
                raise ValueError(msg)
            result = self.engine.and_(result, bits[0])
        return result

    def equality_node(self, left: WireVector, right: WireVector) -> int:
        """Return a BDD node representing equality of two bit vectors."""
        return self._unsigned_equal(self.eval_wire(left), self.eval_wire(right))

    def eval_wire(self, wire: WireVector) -> tuple[int, ...]:
        from pyrtl.corecircuits import as_wires
        from pyrtl.memory import _MemIndexed

        if isinstance(wire, _MemIndexed):
            wire = as_wires(wire)
        cached = self.vector_cache.get(wire)
        if cached is not None:
            return cached

        if isinstance(wire, Const):
            width = wire.bitwidth or max(1, wire.val.bit_length())
            result = tuple(
                self.engine.ONE if (wire.val >> bit) & 1 else self.engine.ZERO
                for bit in range(width)
            )
        elif isinstance(wire, (Input, Register)):
            width = wire.bitwidth or 1
            kind = "register" if isinstance(wire, Register) else "input"
            result = tuple(
                self._root_bit(wire, bit, kind) for bit in range(width)
            )
        else:
            net = self._driver_net(wire)
            if net is None:
                width = wire.bitwidth or 1
                result = tuple(self.engine.ZERO for _ in range(width))
            else:
                result = self._eval_net(net, wire)

        self.vector_cache[wire] = result
        return result

    def _root_bit(
        self,
        wire: WireVector,
        bit: int,
        kind: str,
        read_net: Any = None,
    ) -> int:
        node_id = self.engine.variable()
        logical_variable = self.engine.nodes[node_id].var
        self.root_bits[logical_variable] = _RootBit(
            kind=kind, wire=wire, bit=bit, read_net=read_net
        )
        return node_id

    def _eval_net(self, net: Any, dest_wire: WireVector) -> tuple[int, ...]:
        op = net.op
        if op == "w":
            return self.eval_wire(net.args[0])
        if op == "~":
            return tuple(self.engine.not_(bit) for bit in self.eval_wire(net.args[0]))
        if op in {"&", "|", "^", "n"}:
            left = self.eval_wire(net.args[0])
            right = self.eval_wire(net.args[1])
            if op == "&":
                return tuple(self.engine.and_(a, b) for a, b in zip(left, right))
            if op == "|":
                return tuple(self.engine.or_(a, b) for a, b in zip(left, right))
            if op == "^":
                return tuple(self.engine.xor(a, b) for a, b in zip(left, right))
            return tuple(
                self.engine.not_(self.engine.and_(a, b))
                for a, b in zip(left, right)
            )
        if op == "x":
            selected = self.eval_wire(net.args[0])[0]
            false_case = self.eval_wire(net.args[1])
            true_case = self.eval_wire(net.args[2])
            return tuple(
                self.engine.ite(selected, true_bit, false_bit)
                for true_bit, false_bit in zip(true_case, false_case)
            )
        if op == "s":
            source = self.eval_wire(net.args[0])
            return tuple(source[index] for index in net.op_param)
        if op == "c":
            return self._eval_concat(net.args)
        if op in {"+", "-", "*"}:
            left = self.eval_wire(net.args[0])
            right = self.eval_wire(net.args[1])
            width = dest_wire.bitwidth or max(len(left), len(right))
            if op == "+":
                return self._add_bv(left, right, width)
            if op == "-":
                right_extended = self._zero_extend(right, width)
                negated = tuple(self.engine.not_(bit) for bit in right_extended)
                complement = self._add_bv(negated, self._constant_bits(1, width), width)
                return self._add_bv(self._zero_extend(left, width), complement, width)
            return self._multiply_bv(left, right, width)
        if op in {"<", ">", "="}:
            left = self.eval_wire(net.args[0])
            right = self.eval_wire(net.args[1])
            if op == "<":
                return (self._unsigned_less(left, right),)
            if op == ">":
                return (self._unsigned_less(right, left),)
            return (self._unsigned_equal(left, right),)
        if op == "m":
            width = dest_wire.bitwidth or 1
            return tuple(
                self._root_bit(dest_wire, bit, "memory_read", read_net=net)
                for bit in range(width)
            )
        if op in {"r", "@"}:
            return tuple(self.engine.ZERO for _ in range(dest_wire.bitwidth or 1))
        raise _UnsupportedNet(op)

    @staticmethod
    def _zero_extend(bits: tuple[int, ...], width: int) -> tuple[int, ...]:
        if len(bits) >= width:
            return bits[:width]
        return bits + (BDDEngine.ZERO,) * (width - len(bits))

    def _constant_bits(self, value: int, width: int) -> tuple[int, ...]:
        return tuple(
            self.engine.ONE if (value >> bit) & 1 else self.engine.ZERO
            for bit in range(width)
        )

    def _eval_concat(self, args: Sequence[WireVector]) -> tuple[int, ...]:
        result: list[int] = []
        for arg in reversed(args):
            result.extend(self.eval_wire(arg))
        return tuple(result)

    def _add_bv(
        self,
        left: Sequence[int],
        right: Sequence[int],
        width: int,
    ) -> tuple[int, ...]:
        left_bits = self._zero_extend(tuple(left), width)
        right_bits = self._zero_extend(tuple(right), width)
        result: list[int] = []
        carry = self.engine.ZERO
        for index in range(width):
            addend_a = left_bits[index]
            addend_b = right_bits[index]
            sum_bit = self.engine.xor(self.engine.xor(addend_a, addend_b), carry)
            carry_generate = self.engine.and_(addend_a, addend_b)
            propagate = self.engine.xor(addend_a, addend_b)
            carry_propagate = self.engine.and_(carry, propagate)
            carry = self.engine.or_(carry_generate, carry_propagate)
            result.append(sum_bit)
        return tuple(result)

    def _multiply_bv(
        self,
        left: Sequence[int],
        right: Sequence[int],
        width: int,
    ) -> tuple[int, ...]:
        accumulator = self._constant_bits(0, width)
        for index, left_bit in enumerate(left):
            partial = self._constant_bits(0, width)
            for offset, right_bit in enumerate(right):
                position = index + offset
                if position < width:
                    partial_list = list(partial)
                    partial_list[position] = self.engine.and_(left_bit, right_bit)
                    partial = tuple(partial_list)
            accumulator = self._add_bv(accumulator, partial, width)
        return accumulator

    def _unsigned_less(
        self, left: Sequence[int], right: Sequence[int]
    ) -> int:
        less = self.engine.ZERO
        equal = self.engine.ONE
        width = max(len(left), len(right))
        for index in range(width - 1, -1, -1):
            left_bit = left[index] if index < len(left) else self.engine.ZERO
            right_bit = right[index] if index < len(right) else self.engine.ZERO
            different = self.engine.xor(left_bit, right_bit)
            left_zero_right_one = self.engine.and_(
                self.engine.not_(left_bit), right_bit
            )
            less = self.engine.or_(less, self.engine.and_(equal, left_zero_right_one))
            equal = self.engine.and_(equal, self.engine.not_(different))
        return less

    def _unsigned_equal(self, left: Sequence[int], right: Sequence[int]) -> int:
        result = self.engine.ONE
        width = max(len(left), len(right))
        for index in range(width):
            left_bit = left[index] if index < len(left) else self.engine.ZERO
            right_bit = right[index] if index < len(right) else self.engine.ZERO
            result = self.engine.and_(
                result, self.engine.equivalence(left_bit, right_bit)
            )
        return result

    def make_counterexample(
        self,
        node: int,
        condition_wires: Sequence[WireVector],
        address_pairs: Sequence[tuple[WireVector, WireVector]] = (),
    ) -> Counterexample:
        assignment = self.engine.witness(node)
        root_values: dict[WireVector, int] = {}
        for variable, info in self.root_bits.items():
            root_values.setdefault(info.wire, 0)
            if assignment.get(variable, False):
                root_values[info.wire] = root_values.get(info.wire, 0) | (1 << info.bit)

        verifier = ConcreteCircuitEvaluator(root_values)
        condition_values: dict[str, int] = {}
        verified = True
        for wire in condition_wires:
            try:
                value = verifier.eval_wire(wire)
            except Exception:
                verified = False
                continue
            condition_values[wire.name] = value
            if value != 1:
                verified = False

        address_values: dict[str, int] = {}
        for left_address, right_address in address_pairs:
            try:
                left_value = verifier.eval_wire(left_address)
                right_value = verifier.eval_wire(right_address)
            except Exception:
                verified = False
                continue
            address_values[left_address.name] = left_value
            address_values[right_address.name] = right_value
            if left_value != right_value:
                verified = False

        inputs = {
            wire.name: value
            for wire, value in root_values.items()
            if isinstance(wire, Input)
        }
        registers = {
            wire.name: value
            for wire, value in root_values.items()
            if isinstance(wire, Register)
        }
        memory_values: dict[str, dict[int, int]] = {}
        for info in self.root_bits.values():
            if info.kind != "memory_read" or info.read_net is None:
                continue
            read_net = info.read_net
            memory = read_net.op_param[1]
            address_wire = read_net.args[0]
            try:
                address = verifier.eval_wire(address_wire)
                data = root_values.get(info.wire, 0)
                memory_values.setdefault(memory.name, {})[address] = data
            except Exception:
                continue

        return Counterexample(
            inputs=inputs,
            registers=registers,
            memory_values=memory_values,
            condition_values=condition_values,
            address_values=address_values,
            verified=verified,
        )


class ConcreteCircuitEvaluator:
    """Small exact evaluator used to independently check a BDD witness."""

    def __init__(self, root_values: Mapping[WireVector, int]):
        self.root_values = dict(root_values)
        self.cache: dict[WireVector, int] = {}
        self.net_by_dest: dict[WireVector, Any] = {}
        blocks = {getattr(wire, "_block", None) for wire in root_values}
        from pyrtl.core import working_block

        blocks.add(working_block())
        for block in blocks:
            if block is None:
                continue
            for net in block.logic:
                for dest in net.dests:
                    self.net_by_dest[dest] = net

    def eval_wire(self, wire: WireVector) -> int:
        from pyrtl.corecircuits import as_wires
        from pyrtl.memory import _MemIndexed

        if isinstance(wire, _MemIndexed):
            wire = as_wires(wire)
        if wire in self.cache:
            return self.cache[wire]
        if wire in self.root_values:
            value = self.root_values[wire]
        elif isinstance(wire, Const):
            value = wire.val
        elif isinstance(wire, Input):
            value = self.root_values.get(wire, 0)
        elif isinstance(wire, Register):
            value = self.root_values.get(wire, wire.reset_value or 0)
        else:
            net = self.net_by_dest.get(wire)
            value = self._eval_net(net) if net is not None else 0
        if getattr(wire, "bitwidth", None):
            value &= (1 << wire.bitwidth) - 1
        self.cache[wire] = value
        return value

    def _eval_net(self, net: Any) -> int:
        op = net.op
        if op == "s":
            source = self.eval_wire(net.args[0])
            result = 0
            for source_index in net.op_param[::-1]:
                result = (result << 1) | ((source >> source_index) & 1)
            return result
        if op == "c":
            result = 0
            for arg in net.args:
                arg_value = self.eval_wire(arg)
                result = (result << len(arg)) | arg_value
            return result
        values = [self.eval_wire(arg) for arg in net.args]
        if op == "w":
            return values[0]
        if op == "~":
            return ~values[0]
        if op == "n":
            return ~(values[0] & values[1])
        if op == "&":
            return values[0] & values[1]
        if op == "|":
            return values[0] | values[1]
        if op == "^":
            return values[0] ^ values[1]
        if op == "+":
            return values[0] + values[1]
        if op == "-":
            return values[0] - values[1]
        if op == "*":
            return values[0] * values[1]
        if op == "<":
            return int(values[0] < values[1])
        if op == ">":
            return int(values[0] > values[1])
        if op == "=":
            return int(values[0] == values[1])
        if op == "x":
            return values[2] if values[0] else values[1]
        if op == "m":
            return 0
        if op in {"r", "@"}:
            return 0
        raise _UnsupportedNet(op)


def _normalize_writes(writes: Any) -> list[WriteCandidate]:
    if isinstance(writes, WriteCandidate):
        return [writes]
    if isinstance(writes, WireVector):
        return [WriteCandidate(condition=writes)]
    if isinstance(writes, Mapping):
        return [_candidate_from_mapping(writes)]
    if not isinstance(writes, Sequence) or isinstance(writes, (str, bytes)):
        msg = "writes must be a WriteCandidate, WireVector, mapping, or sequence"
        raise TypeError(msg)
    candidates: list[WriteCandidate] = []
    for write in writes:
        if isinstance(write, WriteCandidate):
            candidates.append(write)
        elif isinstance(write, WireVector):
            candidates.append(WriteCandidate(condition=write))
        elif isinstance(write, Mapping):
            candidates.append(_candidate_from_mapping(write))
        else:
            msg = f"unsupported write declaration: {type(write)!r}"
            raise TypeError(msg)
    return candidates


def _candidate_from_mapping(data: Mapping[str, Any]) -> WriteCandidate:
    condition = data.get("condition", data.get("predicate"))
    if condition is None:
        msg = "write mapping requires a 'condition' or 'predicate' WireVector"
        raise ValueError(msg)
    location = data.get("location")
    if isinstance(location, Mapping):
        fields = SourceLocation.__dataclass_fields__
        location = SourceLocation(
            **{key: location[key] for key in fields if key in location}
        )
    return WriteCandidate(
        condition=condition,
        target=data.get("target"),
        address=data.get("address"),
        data=data.get("data"),
        name=str(data.get("name", "")),
        location=location,
        metadata={key: value for key, value in data.items() if key not in {
            "condition", "predicate", "target", "address", "data", "name", "location"
        }},
    )


def analyze_write_conflicts(
    writes: Any,
    *,
    node_limit: int = 300_000,
    max_subset_checks: int = 4096,
    include_multiway: bool = True,
    consider_addresses: bool = False,
) -> WriteConflictReport:
    """Analyze all supplied write candidates and return a replayable report.

    Candidates with different ``target`` objects are analyzed independently.
    Candidates without a target are treated as one set of writes to the same
    destination.
    """
    started = time.perf_counter()
    candidates = _normalize_writes(writes)
    report = WriteConflictReport(candidates=candidates)
    evaluator = SymbolicConditionEvaluator(node_limit=node_limit)

    groups: dict[Any, list[tuple[int, WriteCandidate]]] = {}
    for index, candidate in enumerate(candidates):
        key = id(candidate.target) if candidate.target is not None else None
        groups.setdefault(key, []).append((index, candidate))

    for group in groups.values():
        _analyze_group(
            group,
            evaluator,
            report,
            max_subset_checks=max_subset_checks,
            include_multiway=include_multiway,
            consider_addresses=consider_addresses,
        )

    if report.findings:
        report.status = STATUS_CONFLICT
    elif report.unknown_indices:
        report.status = STATUS_UNKNOWN
    else:
        report.status = STATUS_EXCLUSIVE
    report.elapsed_seconds = time.perf_counter() - started
    return report


def _analyze_group(
    group: list[tuple[int, WriteCandidate]],
    evaluator: SymbolicConditionEvaluator,
    report: WriteConflictReport,
    *,
    max_subset_checks: int,
    include_multiway: bool,
    consider_addresses: bool,
) -> None:
    nodes: dict[int, int] = {}
    condition_wires: dict[int, list[WireVector]] = {}
    for index, candidate in group:
        wires = candidate.condition_wires()
        condition_wires[index] = wires
        try:
            nodes[index] = evaluator.conjunction(wires)
        except (_AnalysisLimit, _UnsupportedNet, RecursionError) as exc:
            report.unknown_indices.append(index)
            report.notes.append(
                f"candidate {index} could not be analyzed exactly: {exc}"
            )
            nodes[index] = evaluator.engine.ONE

    for index, node in nodes.items():
        if node == evaluator.engine.ZERO:
            report.unreachable_indices.append(index)

    indexed = [index for index, _ in group if index not in report.unknown_indices]
    candidates_by_index = {index: candidate for index, candidate in group}

    def add_finding(indices: tuple[int, ...], kind: str) -> None:
        intersection = evaluator.engine.ONE
        for index in indices:
            intersection = evaluator.engine.and_(intersection, nodes[index])
        address_pairs: list[tuple[WireVector, WireVector]] = []
        if consider_addresses:
            addresses = [candidates_by_index[index].address for index in indices]
            if any(address is None for address in addresses):
                report.unknown_indices.extend(indices)
                report.notes.append(
                    f"overlap {indices} requested address comparison but a candidate "
                    "has no address"
                )
                return
            try:
                for position, left_index in enumerate(indices):
                    for right_index in indices[position + 1 :]:
                        left_address = candidates_by_index[left_index].address
                        right_address = candidates_by_index[right_index].address
                        assert left_address is not None
                        assert right_address is not None
                        address_pairs.append((left_address, right_address))
                        equality = evaluator.equality_node(
                            left_address, right_address
                        )
                        intersection = evaluator.engine.and_(intersection, equality)
            except (_AnalysisLimit, _UnsupportedNet, RecursionError) as exc:
                report.unknown_indices.extend(indices)
                report.notes.append(f"address comparison for {indices} failed: {exc}")
                return
        if intersection == evaluator.engine.ZERO:
            return
        try:
            witness = evaluator.make_counterexample(
                intersection,
                [wire for index in indices for wire in condition_wires[index]],
                address_pairs=address_pairs,
            )
        except (_AnalysisLimit, _UnsupportedNet, RecursionError) as exc:
            report.unknown_indices.extend(indices)
            report.notes.append(f"overlap {indices} has no complete witness: {exc}")
            return
        finding_candidates = [candidates_by_index[index] for index in indices]
        target = finding_candidates[0].target if finding_candidates else None
        report.findings.append(
            ConflictFinding(
                indices=indices,
                kind=kind,
                counterexample=witness,
                candidates=finding_candidates,
                target=target,
                note="Conditions are jointly satisfiable." if witness.verified
                else "Witness was not independently verified.",
            )
        )

    for position, left_index in enumerate(indexed):
        for right_index in indexed[position + 1 :]:
            add_finding((left_index, right_index), "pairwise")

    if include_multiway and len(indexed) >= 3:
        import itertools

        checked = 0
        for size in range(3, len(indexed) + 1):
            for subset in itertools.combinations(indexed, size):
                if checked >= max_subset_checks:
                    report.notes.append(
                        "multi-way subset enumeration stopped after "
                        f"{max_subset_checks} subsets; pairwise results remain exact."
                    )
                    return
                checked += 1
                add_finding(tuple(subset), "multiway")


def check_write_conflicts(writes: Any, **kwargs: Any) -> WriteConflictReport:
    """Analyze writes and raise :class:`WriteConflictError` on overlap."""
    report = analyze_write_conflicts(writes, **kwargs)
    report.raise_if_conflict()
    return report


def analyze_memory_write_conflicts(writes: Any, **kwargs: Any) -> WriteConflictReport:
    """Analyze memory writes and require equal addresses for a conflict.

    Write-enable overlap alone is reported by :func:`analyze_write_conflicts`
    because PyRTL's conditional memory construction multiplexes all writes in
    one port.  This helper is useful when independent memory writers may have
    separate ports and only writes to the same address are data conflicts.
    """
    kwargs.setdefault("consider_addresses", True)
    return analyze_write_conflicts(writes, **kwargs)


class WriteConflictAnalyzer:
    """Incremental collector for write candidates.

    This is a small convenience facade over :func:`analyze_write_conflicts` for
    generators that collect controller and self-test write declarations before
    combining them into one module.
    """

    def __init__(self, *, node_limit: int = 300_000, **kwargs: Any):
        self.candidates: list[WriteCandidate] = []
        self.node_limit = node_limit
        self.kwargs = kwargs

    def add_write(
        self,
        condition: WireVector | Sequence[WireVector],
        *,
        target: Any = None,
        address: WireVector | None = None,
        data: Any = None,
        name: str = "",
        location: SourceLocation | None = None,
        **metadata: Any,
    ) -> WriteCandidate:
        candidate = WriteCandidate(
            condition=condition,
            target=target,
            address=address,
            data=data,
            name=name,
            location=location,
            metadata=metadata,
        )
        self.candidates.append(candidate)
        return candidate

    def analyze(self) -> WriteConflictReport:
        return analyze_write_conflicts(
            self.candidates, node_limit=self.node_limit, **self.kwargs
        )

    def check(self) -> WriteConflictReport:
        return check_write_conflicts(
            self.candidates, node_limit=self.node_limit, **self.kwargs
        )


# Convenience aliases for callers that prefer the report/result terminology.
WriteConflictAnalysis = WriteConflictReport
ConflictReport = WriteConflictReport
ConflictResult = WriteConflictReport
WriteConflictRecord = ConflictFinding
analyze_writes = analyze_write_conflicts
find_write_conflicts = analyze_write_conflicts
check_write_conditions = check_write_conflicts
analyze_memory_writes = analyze_memory_write_conflicts


def check_memory_write_conflicts(writes: Any, **kwargs: Any) -> WriteConflictReport:
    """Analyze memory writes with address equality and raise on conflict."""
    report = analyze_memory_write_conflicts(writes, **kwargs)
    report.raise_if_conflict()
    return report


def analyze_predicate_pair(
    first: WireVector | Sequence[WireVector],
    second: WireVector | Sequence[WireVector],
    *,
    first_location: SourceLocation | None = None,
    second_location: SourceLocation | None = None,
    first_name: str = "",
    second_name: str = "",
    evaluator: SymbolicConditionEvaluator | None = None,
) -> ConflictFinding | None | str:
    """Return a conflict finding, ``None`` for provable exclusion, or ``"unknown"``."""
    first_wires = [first] if isinstance(first, WireVector) else list(first)
    second_wires = [second] if isinstance(second, WireVector) else list(second)
    shared_evaluator = evaluator or SymbolicConditionEvaluator()
    try:
        first_node = shared_evaluator.conjunction(first_wires)
        second_node = shared_evaluator.conjunction(second_wires)
        intersection = shared_evaluator.engine.and_(first_node, second_node)
        if intersection == shared_evaluator.engine.ZERO:
            return None
        witness = shared_evaluator.make_counterexample(
            intersection, first_wires + second_wires
        )
    except (_AnalysisLimit, _UnsupportedNet, RecursionError) as exc:
        return "unknown"

    first_candidate = WriteCandidate(
        condition=first_wires, name=first_name, location=first_location
    )
    second_candidate = WriteCandidate(
        condition=second_wires, name=second_name, location=second_location
    )
    return ConflictFinding(
        indices=(0, 1),
        kind="pairwise",
        counterexample=witness,
        candidates=[first_candidate, second_candidate],
        note=(
            "Conditions are jointly satisfiable."
            if witness.verified
            else "Witness was not independently verified."
        ),
    )
