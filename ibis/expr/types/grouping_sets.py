"""Explicit grouping sets for relational aggregation.

This module implements the ``grouping_sets`` declaration accepted by
:meth:`ibis.expr.types.relations.Table.aggregate` and
:meth:`ibis.expr.types.groupby.GroupedTable.aggregate`.

A grouping set is a sequence of grouping dimensions.  Declaring several
sets at once asks for the relational equivalent of SQL's
``GROUP BY GROUPING SETS (...)``: every declared set produces its own
subtotal (the empty set ``()`` produces the grand total).  Declaring the
sets at the aggregation entry keeps the computation a single relational
operation with one shared output schema instead of forcing the caller to
manually union separately built aggregations.

Every output row carries one grouping flag per declared dimension using
``GROUPING`` semantics:

* ``0`` when the dimension is an actual grouping key for that row.  A real
  group whose key value is itself ``NULL`` therefore keeps flag ``0`` and
  stays distinguishable from a grand-total row whose dimension slot is
  synthetically ``NULL`` and whose flag is ``1``;
* ``1`` when the dimension does not participate in that grouping set.

Backends without native ``GROUPING SETS`` support (SQLite included) execute
the same result through a portable, fully executable plan: one ordinary
aggregation per declared set, each projected onto the shared dimension,
metric and flag slots, combined with ``UNION ALL``.  Because every branch is
a regular aggregation, the empty-input meaning of the existing SQL
aggregations is preserved exactly (for example ``SUM`` over zero rows
returns ``NULL`` while ``COUNT`` returns ``0``, and a non-empty grouping set
simply produces no rows).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import ibis
import ibis.common.exceptions as com
import ibis.expr.datatypes as dt

if TYPE_CHECKING:
    import ibis.expr.types as ir

__all__ = [
    "NormalizedGroupingSets",
    "build_grouping_sets_plan",
    "normalize_grouping_sets",
]


@dataclass(frozen=True)
class GroupingDimension:
    """A canonical grouping dimension shared by every declared set."""

    name: str
    dtype: dt.DataType
    expression: ir.Value


@dataclass(frozen=True)
class NormalizedGroupingSets:
    """The canonical form of a ``grouping_sets`` declaration."""

    dimensions: tuple[GroupingDimension, ...]
    sets: tuple[tuple[str, ...], ...]
    flag_names: tuple[str, ...]


def _iter_raw_sets(grouping_sets: Any):
    """Yield the raw key sequences of each declared grouping set.

    The canonical shape is a sequence of sets, e.g. ``[["region"], []]``.
    A single flat sequence of keys (``["region"]`` or ``("region",)``) is
    accepted as a one-set declaration.  Strings are treated as a single
    column name rather than as a sequence of characters.
    """
    if isinstance(grouping_sets, str) or not isinstance(
        grouping_sets, Sequence
    ):
        raise com.IbisInputError(
            "`grouping_sets` must be a sequence of grouping sets, where each "
            "set is a sequence of grouping keys (for example "
            "`[[\"region\"], []]`); got "
            f"{type(grouping_sets).__name__!r}"
        )

    if len(grouping_sets) == 0:
        raise com.IbisInputError(
            "`grouping_sets` must declare at least one grouping set"
        )

    first = grouping_sets[0]
    nested = isinstance(first, Sequence) and not isinstance(first, (str, bytes))
    if nested:
        for raw_set in grouping_sets:
            if isinstance(raw_set, (str, bytes)) or not isinstance(
                raw_set, Sequence
            ):
                raise com.IbisInputError(
                    "Each element of `grouping_sets` must be a sequence of "
                    "grouping keys; got "
                    f"{type(raw_set).__name__!r}: {raw_set!r}"
                )
            yield tuple(raw_set)
    else:
        yield tuple(grouping_sets)


def _resolve_flag_names(
    dimensions: Sequence[GroupingDimension], grouping_flags: Any
) -> tuple[str, ...]:
    """Resolve the output names of the per-dimension grouping flags."""
    count = len(dimensions)

    if grouping_flags is None or grouping_flags is True:
        return tuple(f"{dimension.name}_grouping" for dimension in dimensions)
    if grouping_flags is False:
        return ()
    if isinstance(grouping_flags, str):
        if count != 1:
            raise com.IbisInputError(
                "A string given to `grouping_flags` names the flag of a single "
                "grouping dimension, but the declaration has "
                f"{count} dimensions; pass a sequence or mapping of flag "
                "names instead"
            )
        return (grouping_flags,)
    if isinstance(grouping_flags, Mapping):
        return tuple(
            grouping_flags.get(dimension.name, f"{dimension.name}_grouping")
            for dimension in dimensions
        )
    if isinstance(grouping_flags, Sequence):
        names = tuple(grouping_flags)
        if len(names) != count:
            raise com.IbisInputError(
                "`grouping_flags` as a sequence must provide one flag name "
                f"per grouping dimension ({count}); got {len(names)}: {names!r}"
            )
        if any(not isinstance(name, str) or not name for name in names):
            raise com.IbisInputError(
                f"Grouping flag names must be non-empty strings; got {names!r}"
            )
        return names

    raise com.IbisInputError(
        "`grouping_flags` must be True, False, a flag column name string (for "
        "a single dimension), a mapping of dimension names to flag names, or "
        f"a sequence of flag names; got {grouping_flags!r}"
    )


def normalize_grouping_sets(
    table: ir.Table, grouping_sets: Any, grouping_flags: Any = True
) -> NormalizedGroupingSets:
    """Bind and canonicalize a ``grouping_sets`` declaration.

    Dimensions are ordered by their first appearance across the declared
    sets.  Sets are deduplicated by their member dimensions independent of
    the order in which those dimensions were written, so
    ``[["a", "b"], ["b", "a"]]`` is treated as a single set while the
    declaration order of the distinct sets is preserved.
    """
    dimensions_by_name: dict[str, GroupingDimension] = {}
    normalized_sets: list[tuple[str, ...]] = []
    seen_set_identities: set[frozenset[str]] = set()

    for raw_keys in _iter_raw_sets(grouping_sets):
        member_names: list[str] = []
        for key in raw_keys:
            for expression in table.bind(key):
                name = expression.get_name()
                if name not in dimensions_by_name:
                    dimensions_by_name[name] = GroupingDimension(
                        name=name,
                        dtype=expression.op().dtype,
                        expression=expression,
                    )
                if name not in member_names:
                    member_names.append(name)

        members = tuple(member_names)
        identity = frozenset(members)
        if identity in seen_set_identities:
            continue
        seen_set_identities.add(identity)
        normalized_sets.append(members)

    if not normalized_sets:
        raise com.IbisInputError(
            "`grouping_sets` does not contain any distinct grouping set"
        )

    dimensions = tuple(dimensions_by_name.values())
    flag_names = _resolve_flag_names(dimensions, grouping_flags)

    if len(set(flag_names)) != len(flag_names):
        raise com.IbisInputError(
            f"Grouping flag column names must be unique; got {flag_names}"
        )

    return NormalizedGroupingSets(
        dimensions=dimensions,
        sets=tuple(normalized_sets),
        flag_names=flag_names,
    )


def build_grouping_sets_plan(
    table: ir.Table,
    metrics: Sequence[ir.Value],
    having: Sequence[ir.BooleanValue],
    grouping_sets: Any,
    grouping_flags: Any = True,
) -> ir.Table:
    """Build the portable ``UNION ALL`` plan for a grouping-sets declaration.

    Each normalized set becomes an ordinary aggregation over ``table`` with
    exactly that set's grouping keys.  Every branch is projected onto the
    same output slots: canonical dimension columns (synthetically typed
    ``NULL`` for dimensions absent from the set), the metric columns in the
    order they were bound, and one ``0``/``1`` grouping flag per dimension.
    The branches are combined with ``UNION ALL`` (never ``UNION``), so
    identical rows produced by distinct declared sets are preserved as the
    distinct grouping levels they are.
    """
    normalized = normalize_grouping_sets(table, grouping_sets, grouping_flags)

    metric_expressions = tuple(metrics)
    metric_names = tuple(metric.get_name() for metric in metric_expressions)

    reserved_names = {
        *(dimension.name for dimension in normalized.dimensions),
        *metric_names,
    }
    for flag_name in normalized.flag_names:
        if flag_name in reserved_names:
            raise com.IbisInputError(
                f"Grouping flag column {flag_name!r} conflicts with an "
                "existing grouping or metric column name; pass an explicit "
                "`grouping_flags` mapping or sequence to choose a different "
                "flag name"
            )

    branches: list[ir.Table] = []
    for members in normalized.sets:
        member_set = frozenset(members)
        by_keys = [
            dimension.expression
            for dimension in normalized.dimensions
            if dimension.name in member_set
        ]

        # Every branch is a regular aggregation, so filtering (the parent
        # relation), HAVING and empty-input semantics follow the existing
        # aggregation implementation exactly.
        branch = table.aggregate(
            metric_expressions, by=by_keys, having=tuple(having)
        )

        selections: list[ir.Value] = []
        for dimension in normalized.dimensions:
            if dimension.name in member_set:
                selections.append(branch[dimension.name])
            else:
                selections.append(
                    ibis.null().cast(dimension.dtype).name(dimension.name)
                )

        for metric_name in metric_names:
            selections.append(branch[metric_name])

        if normalized.flag_names:
            for dimension, flag_name in zip(
                normalized.dimensions, normalized.flag_names
            ):
                participates = dimension.name in member_set
                selections.append(
                    ibis.literal(0 if participates else 1)
                    .cast("int64")
                    .name(flag_name)
                )

        branches.append(branch.select(*selections))

    plan = branches[0]
    for branch in branches[1:]:
        plan = plan.union(branch)
    return plan
