"""Sparse versioned read-only tables with validity and source metadata.

A wide address space usually contains only a few configured locations.  This
module builds priority comparison/multiplexer logic for exactly those declared
rules instead of initializing one word for every address.  Every read returns
three independent signals:

* ``data`` is the payload at the resolved location (zero for an inactive
  tombstone or an unmapped hole);
* ``valid`` says whether the resolved rule is an active configuration entry;
* ``source`` is the identifier of the layer that made the resolution.  Source
  ``0`` is reserved for an unmapped hole.

An explicit zero is therefore represented by ``value=0, active=True``, while a
revoked old entry is represented by ``None`` or ``SparseCell(active=False)``.
Both can have identical data bits but different ``valid`` and ``source``.

A version view is an ordered sequence of layers, from highest precedence to
lowest precedence.  A higher layer may override an exact address or a declared
range.  If it has no matching rule, resolution falls through to the next layer;
undefined holes are never covered by a neighboring rule.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Mapping, NamedTuple, Sequence

import pyrtl
from pyrtl.pyrtlexceptions import PyrtlError
from pyrtl.wire import WireVectorLike

SOURCE_HOLE = 0

@dataclass(frozen=True)
class SparseCell:
    """One sparse cell payload and its existence state."""

    value: int = 0
    active: bool = True

    @classmethod
    def zero(cls) -> "SparseCell":
        """Create an active cell whose stored data is explicitly zero."""
        return cls(value=0, active=True)

    @classmethod
    def revoked(cls) -> "SparseCell":
        """Create a tombstone that revokes a lower-precedence location."""
        return cls(value=0, active=False)


@dataclass(frozen=True)
class SparseEntry:
    """An exact-address rule with an explicit address and cell state."""

    address: int
    value: int = 0
    active: bool = True

    @classmethod
    def zero(cls, address: int) -> "SparseEntry":
        return cls(address=address, value=0, active=True)

    @classmethod
    def revoked(cls, address: int) -> "SparseEntry":
        return cls(address=address, value=0, active=False)


@dataclass(frozen=True)
class SparseRange:
    """A contiguous inclusive address window with one cell state."""

    start: int
    end: int
    value: int = 0
    active: bool = True


SparseWindow = SparseRange


CellSpec = int | SparseCell | SparseEntry | None


@dataclass
class SparseLayer:
    """A named precedence layer containing exact entries and ranges."""

    name: str
    entries: Mapping[int, CellSpec] = field(default_factory=dict)
    ranges: Sequence[SparseRange] = field(default_factory=tuple)
    source_id: int | None = None


class SparseReadout(NamedTuple):
    """Hardware wires produced by one read port."""

    data: pyrtl.WireVector
    valid: pyrtl.WireVector
    source: pyrtl.WireVector


class SparseLookup(NamedTuple):
    """Software reference result for one address and version."""

    value: int
    present: bool
    source: int
    layer: str | None


@dataclass(frozen=True)
class _Rule:
    address: int | None
    start: int | None
    end: int | None
    value: int
    active: bool
    source: int
    layer_name: str

    def matches(self, address: int) -> bool:
        if self.address is not None:
            return address == self.address
        return self.start <= address <= self.end


@dataclass(frozen=True)
class _LayerRules:
    name: str
    source_id: int
    rules: tuple[_Rule, ...]


def _priority_select(
    hits: Sequence[pyrtl.WireVector],
    values: Sequence[pyrtl.WireVector],
    default: pyrtl.WireVector | int,
) -> pyrtl.WireVector:
    result = pyrtl.as_wires(default)
    for hit, value in zip(reversed(hits), reversed(values), strict=True):
        result = pyrtl.select(hit, value, result)
    return result


class SparseVersionedRom:
    """Compact multi-version sparse ROM with per-port validity and source.

    ``views`` maps a runtime version code to layer indices in precedence order,
    highest first.  The common two-version overlay configuration is available
    through :meth:`two_version_overlay`.
    """

    def __init__(
        self,
        bitwidth: int,
        addrwidth: int,
        layers: Sequence[SparseLayer],
        views: Mapping[int, Sequence[int]] | None = None,
        *,
        source_width: int | None = None,
        name: str = "sparse_versioned_rom",
    ):
        if not isinstance(bitwidth, int) or bitwidth < 1:
            raise PyrtlError("bitwidth must be a positive integer")
        if not isinstance(addrwidth, int) or addrwidth < 1:
            raise PyrtlError("addrwidth must be a positive integer")
        if not layers:
            raise PyrtlError("at least one sparse layer is required")

        self.bitwidth = bitwidth
        self.addrwidth = addrwidth
        self.address_limit = 1 << addrwidth
        self.name = name
        self.layers = tuple(layers)
        self._layer_rules = self._normalize_layers()

        if views is None:
            if len(self._layer_rules) == 1:
                views = {0: (0,)}
            else:
                views = {index: (index,) for index in range(len(self._layer_rules))}

        normalized_views: dict[int, tuple[int, ...]] = {}
        for version, layer_order in views.items():
            version_code = int(version)
            order = tuple(int(index) for index in layer_order)
            if not order:
                raise PyrtlError(
                    f"version {version_code} must select at least one layer"
                )
            for layer_index in order:
                if not 0 <= layer_index < len(self._layer_rules):
                    raise PyrtlError(
                        f"version {version_code} references unknown layer {layer_index}"
                    )
            normalized_views[version_code] = order

        if not normalized_views:
            raise PyrtlError("at least one version view is required")
        self.views = dict(sorted(normalized_views.items()))
        self.version_ids = tuple(self.views)
        self.version_width = max(1, max(self.version_ids).bit_length())

        maximum_source = max(layer.source_id for layer in self._layer_rules)
        required_source_width = max(1, maximum_source.bit_length())
        self.source_width = source_width or required_source_width
        if self.source_width < required_source_width:
            raise PyrtlError(
                "source_width "
                f"{self.source_width} cannot encode source {maximum_source}"
            )

    @classmethod
    def two_version_overlay(
        cls,
        *,
        bitwidth: int = 8,
        addrwidth: int = 11,
        base: Mapping[int, CellSpec],
        overlay: Mapping[int, CellSpec],
        base_name: str = "base",
        overlay_name: str = "revision",
        source_width: int | None = None,
        name: str = "calibration_sparse_rom",
    ) -> "SparseVersionedRom":
        """Build the base-plus-revision overlay used by the calibration scenario.

        Version ``0`` observes only ``base``.  Version ``1`` resolves
        ``overlay`` first and falls through to ``base`` for addresses that the
        overlay does not declare.  Use ``None`` or :meth:`SparseCell.revoked`
        for an overlay location that revokes an old base entry.
        """
        base_layer = SparseLayer(base_name, dict(base), source_id=1)
        overlay_layer = SparseLayer(overlay_name, dict(overlay), source_id=2)
        return cls(
            bitwidth=bitwidth,
            addrwidth=addrwidth,
            layers=(base_layer, overlay_layer),
            views={0: (0,), 1: (1, 0)},
            source_width=source_width,
            name=name,
        )

    def _normalize_layers(self) -> tuple[_LayerRules, ...]:
        normalized = []
        for layer_index, layer in enumerate(self.layers):
            source_id = (
                layer.source_id
                if layer.source_id is not None
                else layer_index + 1
            )
            if source_id <= SOURCE_HOLE:
                raise PyrtlError("layer source identifiers must be positive")
            rules = []
            for address, cell in layer.entries.items():
                rules.append(
                    self._make_exact_rule(address, cell, source_id, layer.name)
                )
            for window in layer.ranges:
                rules.append(
                    self._make_range_rule(window, source_id, layer.name)
                )
            normalized.append(
                _LayerRules(layer.name, source_id, tuple(rules))
            )
        return tuple(normalized)

    def _validate_address(self, address: int) -> None:
        if not isinstance(address, int) or isinstance(address, bool):
            raise PyrtlError("address must be an integer")
        if not 0 <= address < self.address_limit:
            raise PyrtlError(
                f"address {address} is outside addrwidth {self.addrwidth}"
            )

    def _validate_value(self, value: int) -> int:
        if not isinstance(value, int) or isinstance(value, bool):
            raise PyrtlError("cell value must be an integer")
        if not 0 <= value < (1 << self.bitwidth):
            raise PyrtlError(
                f"value {value} does not fit in {self.bitwidth} data bits"
            )
        return value

    def _make_exact_rule(
        self,
        address: int,
        cell: CellSpec,
        source_id: int,
        layer_name: str,
    ) -> _Rule:
        self._validate_address(address)
        if cell is None:
            value, active = 0, False
        elif isinstance(cell, SparseCell):
            value = self._validate_value(cell.value)
            active = bool(cell.active)
        elif isinstance(cell, SparseEntry):
            if cell.address != address:
                raise PyrtlError(
                    "SparseEntry address does not match its mapping key"
                )
            value = self._validate_value(cell.value)
            active = bool(cell.active)
        elif isinstance(cell, int):
            value = self._validate_value(cell)
            active = True
        else:
            raise PyrtlError(f"unsupported sparse cell specification: {type(cell)!r}")
        return _Rule(address, None, None, value, active, source_id, layer_name)

    def _make_range_rule(
        self,
        window: SparseRange,
        source_id: int,
        layer_name: str,
    ) -> _Rule:
        self._validate_address(window.start)
        self._validate_address(window.end)
        if window.start > window.end:
            raise PyrtlError("SparseRange start must not be greater than end")
        value = self._validate_value(window.value)
        return _Rule(
            None,
            window.start,
            window.end,
            value,
            bool(window.active),
            source_id,
            layer_name,
        )

    def rules_for_version(self, version: int) -> tuple[_Rule, ...]:
        """Return normalized rules in hardware resolution order for a version."""
        version_code = int(version)
        try:
            layer_order = self.views[version_code]
        except KeyError as exc:
            raise PyrtlError(f"unknown version {version_code}") from exc
        rules = []
        for layer_index in layer_order:
            rules.extend(self._layer_rules[layer_index].rules)
        return tuple(rules)

    def lookup(self, address: int, version: int = 0) -> SparseLookup:
        """Evaluate the same precedence model used by the generated hardware."""
        self._validate_address(address)
        for rule in self.rules_for_version(version):
            if rule.matches(address):
                value = rule.value if rule.active else 0
                return SparseLookup(
                    value=value,
                    present=rule.active,
                    source=rule.source,
                    layer=rule.layer_name,
                )
        return SparseLookup(
            value=0,
            present=False,
            source=SOURCE_HOLE,
            layer=None,
        )

    def read(
        self,
        addr: WireVectorLike,
        version: WireVectorLike | None = None,
    ) -> SparseReadout:
        """Create one combinational read port.

        The returned wires are driven by sparse address/range comparators and
        priority multiplexers.  Address and version changes are accepted every
        cycle with no enable or stall state; each call creates an independent
        port.
        """
        address_wire = pyrtl.as_wires(
            addr, bitwidth=self.addrwidth, truncating=False
        )
        if len(address_wire) > self.addrwidth:
            raise PyrtlError("read address is wider than the ROM address width")

        if version is None:
            version = 0

        if isinstance(version, int) and not isinstance(version, pyrtl.WireVector):
            return self._build_view(address_wire, version)
        if isinstance(version, pyrtl.Const):
            static_version = version.val & ((1 << version.bitwidth) - 1)
            if static_version in self.views:
                return self._build_view(address_wire, static_version)

        version_wire = pyrtl.as_wires(version)
        view_readouts = [
            self._build_view(address_wire, version_code)
            for version_code in self.version_ids
        ]
        version_hits = [
            version_wire == pyrtl.Const(version_code, self.version_width)
            for version_code in self.version_ids
        ]
        return SparseReadout(
            _priority_select(
                version_hits,
                [readout.data for readout in view_readouts],
                pyrtl.Const(0, self.bitwidth),
            ),
            _priority_select(
                version_hits,
                [readout.valid for readout in view_readouts],
                pyrtl.Const(0, 1),
            ),
            _priority_select(
                version_hits,
                [readout.source for readout in view_readouts],
                pyrtl.Const(SOURCE_HOLE, self.source_width),
            ),
        )

    def _build_view(
        self, address_wire: pyrtl.WireVector, version: int
    ) -> SparseReadout:
        rules = self.rules_for_version(version)
        if not rules:
            return SparseReadout(
                pyrtl.Const(0, self.bitwidth),
                pyrtl.Const(0, 1),
                pyrtl.Const(SOURCE_HOLE, self.source_width),
            )

        hits = []
        data_values = []
        valid_values = []
        source_values = []
        for rule in rules:
            hits.append(self._rule_hit(address_wire, rule))
            data_values.append(
                pyrtl.Const(rule.value if rule.active else 0, self.bitwidth)
            )
            valid_values.append(pyrtl.Const(int(rule.active), 1))
            source_values.append(pyrtl.Const(rule.source, self.source_width))

        return SparseReadout(
            _priority_select(
                hits, data_values, pyrtl.Const(0, self.bitwidth)
            ),
            _priority_select(hits, valid_values, pyrtl.Const(0, 1)),
            _priority_select(
                hits,
                source_values,
                pyrtl.Const(SOURCE_HOLE, self.source_width),
            ),
        )

    @staticmethod
    def _rule_hit(address_wire: pyrtl.WireVector, rule: _Rule) -> pyrtl.WireVector:
        if rule.address is not None:
            return address_wire == rule.address
        in_window = (address_wire >= rule.start) & (address_wire <= rule.end)
        return in_window


SparseRom = SparseVersionedRom


def sparse_versioned_rom(
    bitwidth: int,
    addrwidth: int,
    layers: Sequence[SparseLayer],
    views: Mapping[int, Sequence[int]] | None = None,
    *,
    source_width: int | None = None,
    name: str = "sparse_versioned_rom",
) -> SparseVersionedRom:
    """Functional constructor for :class:`SparseVersionedRom`."""
    return SparseVersionedRom(
        bitwidth=bitwidth,
        addrwidth=addrwidth,
        layers=layers,
        views=views,
        source_width=source_width,
        name=name,
    )


def output_readout(
    readout: SparseReadout, prefix: str
) -> tuple[pyrtl.Output, pyrtl.Output, pyrtl.Output]:
    """Attach named ``*_data``, ``*_valid`` and ``*_source`` outputs."""
    data_output = pyrtl.Output(readout.data.bitwidth, f"{prefix}_data")
    data_output <<= readout.data
    valid_output = pyrtl.Output(1, f"{prefix}_valid")
    valid_output <<= readout.valid
    source_output = pyrtl.Output(readout.source.bitwidth, f"{prefix}_source")
    source_output <<= readout.source
    return data_output, valid_output, source_output
