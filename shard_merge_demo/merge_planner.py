# Mergeable partial aggregation states over shard tables.
#
# The planner models the same aggregation entry point (a fixed SELECT list with
# count / sum / average / min-max / distinct measures) in two physical ways:
#
# - Distributed plan: each shard emits a compact local state; the coordinator
#   merges those states with a second aggregation, without re-scanning raw rows.
# - Plain plan: a single complete table still gets the original one-shot SQL.
#
# Mergeability is classified explicitly so callers never present a precise
# result for a measure whose local summaries cannot support one.

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Optional


class Channel(Enum):
    """Where a local state lives.

    SCALAR states are one value per group and commute/associate into the
    coordinator GROUP BY. RELATION states carry per-row identity and need a
    separate channel because identity cannot be compressed into a scalar.
    """

    SCALAR = "scalar"
    RELATION = "relation"


class MergeStatus(Enum):
    EXACT = "exact"                  # summaries suffice for a precise merge
    NON_EXACT = "non-exact"          # only bounds / an estimate can be produced
    NOT_MERGEABLE = "not-mergeable"  # every local summary loses required info


@dataclass(frozen=True)
class State:
    """One component of a shard's local state."""

    alias: str
    sql_expr: str
    channel: Channel = Channel.SCALAR


@dataclass(frozen=True)
class Measure:
    name: str
    kind: str
    states: tuple[State, ...]
    final_sql: str
    merge_status: MergeStatus
    note: str
    plain_sql: str
    relation_state: Optional[State] = None
    identity_expr: Optional[str] = None
    identity_nullable: bool = True


@dataclass(frozen=True)
class Diagnostic:
    measure: str
    status: MergeStatus
    state_boundary: str
    message: str


# ---------------------------------------------------------------------------
# Measure registry
# ---------------------------------------------------------------------------

def _scalar_states(kind: str, column: str) -> tuple[State, ...]:
    if kind == "count_star":
        return (State("cnt_rows", "COUNT(*)"),)
    if kind == "count":
        # Same entry rule as plain SQL: NULLs are excluded by COUNT(column).
        return (State(f"cnt_nonnull_{column}", f"COUNT({column})"),)
    if kind == "sum":
        # SUM over an empty/NULL group is NULL; SUMs add across shards.
        return (State(f"sum_{column}", f"SUM({column})"),)
    if kind == "avg":
        # An average is never a scalar summary by itself. Keep the weighted
        # (sum, non-null count) pair so the global value is weight-correct.
        return (
            State(f"sum_{column}", f"SUM({column})"),
            State(f"cnt_nonnull_{column}", f"COUNT({column})"),
        )
    if kind == "min":
        return (State(f"min_{column}", f"MIN({column})"),)
    if kind == "max":
        return (State(f"max_{column}", f"MAX({column})"),)
    if kind == "count_distinct":
        # Scalar channel only: the shard discards identity, so cross-shard
        # duplicates can no longer be detected.
        return (State(f"distinct_cnt_{column}", f"COUNT(DISTINCT {column})"),)
    raise ValueError(f"unknown measure kind {kind!r}")


def build_measure(
    name: str,
    kind: str,
    *,
    column: Optional[str] = None,
    weight_column: Optional[str] = None,
    distinct_mode: str = "exact",
) -> Measure:
    """Build a measure descriptor for one entry in the SELECT list."""

    column = column or name
    note = ""
    relation_state: Optional[State] = None
    identity_expr: Optional[str] = None

    if kind == "count_star":
        states = _scalar_states(kind, column)
        final_sql = "COALESCE(SUM(cnt_rows), 0) AS cnt_rows"
        status = MergeStatus.EXACT
        note = "Row counts add exactly; NULL rows are included by COUNT(*)."
        plain_sql = "COUNT(*) AS cnt_rows"

    elif kind == "count":
        states = _scalar_states(kind, column)
        final_sql = f"COALESCE(SUM(cnt_nonnull_{column}), 0) AS {name}"
        status = MergeStatus.EXACT
        note = f"COUNT({column}) counts non-null values; local counts add exactly."
        plain_sql = f"COUNT({column}) AS {name}"

    elif kind == "sum":
        states = _scalar_states(kind, column)
        final_sql = f"SUM(sum_{column}) AS {name}"
        status = MergeStatus.EXACT
        note = "SUM is associative; an all-NULL group stays NULL, matching plain SQL."
        plain_sql = f"SUM({column}) AS {name}"

    elif kind == "avg":
        states = _scalar_states(kind, column)
        final_sql = (
            f"CAST(SUM(sum_{column}) AS DOUBLE) / NULLIF(SUM(cnt_nonnull_{column}), 0) "
            f"AS {name}"
        )
        status = MergeStatus.EXACT
        note = (
            "Merged as SUM / COUNT, never as an average of local averages: "
            "shards have different weights (their non-null row counts)."
        )
        plain_sql = f"AVG({column}) AS {name}"

    elif kind == "weighted_avg":
        if weight_column is None:
            raise ValueError("weighted_avg requires weight_column")
        weight = weight_column
        # Weighted mean = SUM(value * weight) / SUM(weight). Both numerator and
        # denominator are associative, so the weighted measure merges exactly
        # while AVG(local averages) would silently drop the weight difference.
        states = (
            State(f"w_sum_num_{column}", f"SUM({column} * {weight})"),
            State(f"w_sum_den_{column}", f"SUM({weight})"),
        )
        final_sql = (
            f"CAST(SUM(w_sum_num_{column}) AS DOUBLE) / NULLIF(SUM(w_sum_den_{column}), 0) "
            f"AS {name}"
        )
        status = MergeStatus.EXACT
        note = (
            "Weighted average merges via numerator/denominator sums; local "
            "means cannot be averaged because each shard carries a different "
            "total weight."
        )
        plain_sql = (
            f"CAST(SUM({column} * {weight}) AS DOUBLE) / "
            f"NULLIF(SUM({weight}), 0) AS {name}"
        )

    elif kind == "min":
        states = _scalar_states(kind, column)
        final_sql = f"MIN(min_{column}) AS {name}"
        status = MergeStatus.EXACT
        note = "MIN/MIN is associative and preserves the all-NULL group as NULL."
        plain_sql = f"MIN({column}) AS {name}"

    elif kind == "max":
        states = _scalar_states(kind, column)
        final_sql = f"MAX(max_{column}) AS {name}"
        status = MergeStatus.EXACT
        note = "MAX/MAX is associative and preserves the all-NULL group as NULL."
        plain_sql = f"MAX({column}) AS {name}"

    elif kind == "count_distinct":
        identity_expr = column
        if distinct_mode == "exact":
            # Exact mode adds a relation channel: the shard keeps the distinct
            # identities themselves so a cross-shard duplicate (e.g. id=7 on
            # both shards) is counted once at the coordinator.
            relation_state = State(
                f"distinct_ids_{column}",
                f"DISTINCT {column}",
                Channel.RELATION,
            )
            states = ()
            final_sql = f"COUNT(DISTINCT {column}) AS {name}"
            status = MergeStatus.EXACT
            note = (
                "Exact distinct needs a relation state of distinct identities; "
                "the coordinator dedupes across shards, so id=7 is counted once."
            )
        elif distinct_mode == "counts_only":
            states = _scalar_states(kind, column)
            # max(local counts) <= true distinct <= sum(local counts).
            final_sql = (
                f"MAX(distinct_cnt_{column}) AS {name}_lower_bound, "
                f"SUM(distinct_cnt_{column}) AS {name}_upper_bound"
            )
            status = MergeStatus.NON_EXACT
            note = (
                "With only local distinct counts the overlap is unknown: the "
                "answer lies in [max(local), sum(local)] and must not be "
                "labelled exact. SUM overcounts id=7; MAX undercounts ids "
                "that never overlap."
            )
        else:
            raise ValueError("distinct_mode must be 'exact' or 'counts_only'")
        plain_sql = f"COUNT(DISTINCT {column}) AS {name}"

    elif kind == "median":
        # Every scalar summary destroys the ordered distribution; no fixed
        # local state recomputes the global median exactly.
        states = ()
        final_sql = ""
        status = MergeStatus.NOT_MERGEABLE
        note = (
            "Median needs the full ordered value distribution; no fixed local "
            "summary preserves it. The planner refuses a distributed plan and "
            "falls back to scanning the complete table in one query."
        )
        plain_sql = f"MEDIAN({column}) AS {name}"

    else:
        raise ValueError(f"unknown measure kind {kind!r}")

    return Measure(
        name=name,
        kind=kind,
        states=states,
        final_sql=final_sql,
        merge_status=status,
        note=note,
        plain_sql=plain_sql,
        relation_state=relation_state,
        identity_expr=identity_expr,
    )


# ---------------------------------------------------------------------------
# Diagnostics
# ---------------------------------------------------------------------------

def build_diagnostics(measures: list[Measure]) -> list[Diagnostic]:
    diagnostics: list[Diagnostic] = []
    for measure in measures:
        if measure.merge_status is MergeStatus.EXACT:
            boundary = (
                "relation state (distinct identities)"
                if measure.relation_state is not None
                else "scalar state per group"
            )
        elif measure.merge_status is MergeStatus.NON_EXACT:
            boundary = "scalar state per group; identity discarded"
        else:
            boundary = "no fixed local state is sufficient"
        diagnostics.append(
            Diagnostic(
                measure=measure.name,
                status=measure.merge_status,
                state_boundary=boundary,
                message=measure.note,
            )
        )
    return diagnostics


# ---------------------------------------------------------------------------
# SQL generation
# ---------------------------------------------------------------------------

@dataclass
class DistributedPlan:
    local_scalar_sql: list[str]
    merge_scalar_sql: str
    local_relation_sql: list[str] = field(default_factory=list)
    merge_relation_sql: Optional[str] = None
    excluded_measures: list[str] = field(default_factory=list)


def _group_cols_sql(group_by: list[str]) -> str:
    return ", ".join(group_by)


def _dedup_states(measures: list[Measure]) -> list[State]:
    """Repeated reads of one column share one state slot (same expression)."""

    seen: dict[str, State] = {}
    for measure in measures:
        for state in measure.states:
            seen.setdefault(state.alias, state)
    return list(seen.values())


def render_distributed_plan(
    shards: list[str], group_by: list[str], measures: list[Measure]
) -> DistributedPlan:
    mergeable = [m for m in measures if m.merge_status is not MergeStatus.NOT_MERGEABLE]
    excluded = [m.name for m in measures if m.merge_status is MergeStatus.NOT_MERGEABLE]

    states = _dedup_states(mergeable)
    group_select = _group_cols_sql(group_by)
    state_select = ",\n       ".join(f"{s.sql_expr} AS {s.alias}" for s in states)

    local_scalar_sql = [
        (
            f"-- shard {shard}: local scalar state, one row per group\n"
            f"SELECT {group_select},\n       {state_select}\n"
            f"FROM {shard}\nGROUP BY {group_select};"
        )
        for shard in shards
    ]

    stacked = "\nUNION ALL\n".join(
        f"  SELECT {group_select}, {', '.join(s.alias for s in states)} "
        f"FROM local_state_{shard}"
        for shard in shards
    )
    scalar_measures = [
        m for m in mergeable if m.final_sql and m.relation_state is None
    ]
    final_select = ",\n       ".join(m.final_sql for m in scalar_measures)
    merge_scalar_sql = (
        "-- coordinator: combine compact states; raw business rows are never read\n"
        "WITH stacked AS (\n"
        f"{stacked}\n"
        ")\n"
        f"SELECT {group_select},\n       {final_select}\n"
        f"FROM stacked\nGROUP BY {group_select}\nORDER BY {group_select};"
    )

    relation_measures = [m for m in mergeable if m.relation_state is not None]
    local_relation_sql: list[str] = []
    merge_relation_sql: Optional[str] = None

    if relation_measures:
        local_relation_sql = [
            (
                f"-- shard {shard}: relation state, distinct identities only\n"
                f"SELECT DISTINCT {group_select}, "
                f"{', '.join(m.identity_expr for m in relation_measures)}\n"
                f"FROM {shard}\n"
                f"WHERE {' IS NOT NULL OR '.join(m.identity_expr for m in relation_measures)} "
                "IS NOT NULL;"
            )
            for shard in shards
        ]
        rel_stacked = "\nUNION ALL\n".join(
            f"  SELECT {group_select}, "
            f"{', '.join(m.identity_expr for m in relation_measures)} "
            f"FROM distinct_state_{shard}"
            for shard in shards
        )
        distinct_final = ",\n       ".join(
            f"COUNT(DISTINCT {m.identity_expr}) AS {m.name}" for m in relation_measures
        )
        merge_relation_sql = (
            "-- coordinator merge on the identity channel; cross-shard duplicates "
            "collapse here\n"
            "WITH rel_stacked AS (\n"
            f"{rel_stacked}\n"
            ")\n"
            f"SELECT {group_select},\n       {distinct_final}\n"
            f"FROM rel_stacked\nGROUP BY {group_select}\nORDER BY {group_select};"
        )

    return DistributedPlan(
        local_scalar_sql=local_scalar_sql,
        merge_scalar_sql=merge_scalar_sql,
        local_relation_sql=local_relation_sql,
        merge_relation_sql=merge_relation_sql,
        excluded_measures=excluded,
    )


def render_plain_sql(table: str, group_by: list[str], measures: list[Measure]) -> str:
    """A complete table keeps the original single-pass aggregation SQL."""

    group_select = _group_cols_sql(group_by)
    select_list = ",\n       ".join(m.plain_sql for m in measures)
    return (
        "-- plain plan: one aggregate over the complete table, unchanged SQL shape\n"
        f"SELECT {group_select},\n       {select_list}\n"
        f"FROM {table}\nGROUP BY {group_select}\nORDER BY {group_select};"
    )
