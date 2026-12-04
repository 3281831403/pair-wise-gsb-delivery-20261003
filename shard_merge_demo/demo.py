"""In-memory SQLite demo of mergeable partial aggregation states.

Run:  python shard_merge_demo/demo.py
"""

from __future__ import annotations

import sqlite3
import sys

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

from merge_planner import (
    MergeStatus,
    build_diagnostics,
    build_measure,
    render_distributed_plan,
    render_plain_sql,
)

SHARDS = ["shard_a", "shard_b"]
GROUP_BY = ["gid"]

ROWS_A = [
    # gid, value, object id, weight
    ("g1", 2, 7, 1),
    ("g2", 10, 7, 1),
    ("g3", None, None, 1),
]
ROWS_B = [
    ("g1", 4, 7, 1),   # object id=7 repeats across shards
    ("g1", 6, 9, 2),
    ("g1", None, 11, 1),
    ("g3", None, None, 1),
]


def section(title: str) -> None:
    print("\n" + "=" * 78)
    print(title)
    print("=" * 78)


def setup_db() -> sqlite3.Connection:
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.execute(
        "CREATE TABLE shard_a (gid TEXT, val INTEGER, obj_id INTEGER, w INTEGER)"
    )
    con.execute(
        "CREATE TABLE shard_b (gid TEXT, val INTEGER, obj_id INTEGER, w INTEGER)"
    )
    con.executemany("INSERT INTO shard_a VALUES (?, ?, ?, ?)", ROWS_A)
    con.executemany("INSERT INTO shard_b VALUES (?, ?, ?, ?)", ROWS_B)
    con.commit()
    return con


def make_measures(distinct_mode: str):
    return [
        build_measure("cnt_rows", "count_star"),
        build_measure("n_values", "count", column="val"),
        build_measure("sum_values", "sum", column="val"),
        build_measure("avg_values", "avg", column="val"),
        build_measure("wavg_values", "weighted_avg", column="val", weight_column="w"),
        build_measure("min_value", "min", column="val"),
        build_measure("max_value", "max", column="val"),
        build_measure(
            "n_distinct_id", "count_distinct", column="obj_id",
            distinct_mode=distinct_mode,
        ),
        build_measure("median_value", "median", column="val"),
    ]


def show(rows: sqlite3.Cursor | list[sqlite3.Row]) -> None:
    rows = list(rows)
    if not rows:
        print("(no rows)")
        return
    cols = rows[0].keys()
    print(" | ".join(cols))
    for row in rows:
        print(" | ".join("" if row[c] is None else str(row[c]) for c in cols))


def materialize(con, sql: str, table: str) -> list[sqlite3.Row]:
    con.execute(f"DROP TABLE IF EXISTS {table}")
    con.execute(f"CREATE TEMP TABLE {table} AS {sql.rstrip(';')}")
    return con.execute(f"SELECT * FROM {table}").fetchall()


def main() -> None:
    con = setup_db()

    section("0. 分片原始数据（每个分片只扫描自己的业务行）")
    for shard in SHARDS:
        print(f"-- {shard}")
        show(con.execute(f"SELECT * FROM {shard} ORDER BY gid, val"))

    measures = make_measures("exact")
    plan = render_distributed_plan(SHARDS, GROUP_BY, measures)

    section("1. 诊断：每个度量需要哪类局部状态，能否精确合并")
    for diag in build_diagnostics(measures):
        print(f"[{diag.status.value:>13}] {diag.measure:<13} 边界={diag.state_boundary}")
        print(f"                 {diag.message}")
    print(f"\n分布式计划拒绝执行的度量: {plan.excluded_measures}（回退到整表单查询）")

    section("2. 局部标量状态 SQL（每分片每分组一行；同列重复读取共享状态槽）")
    for sql in plan.local_scalar_sql:
        print(sql)
    scalar_states = {}
    for shard, sql in zip(SHARDS, plan.local_scalar_sql):
        scalar_states[shard] = materialize(con, sql, f"local_state_{shard}")
        print(f"-- local_state_{shard} 实际行数: {len(scalar_states[shard])} "
              f"（业务行数: {con.execute(f'SELECT COUNT(*) c FROM {shard}').fetchone()['c']}）")

    section("3. 协调者合并 SQL（只读局部状态，不再扫描原始业务数据）")
    print(plan.merge_scalar_sql)
    scalar_result = con.execute(plan.merge_scalar_sql).fetchall()
    show(scalar_result)

    section("4. distinct 的关系状态：保留身份，跨片 id=7 只算一次")
    for sql in plan.local_relation_sql:
        print(sql)
    for shard, sql in zip(SHARDS, plan.local_relation_sql):
        materialize(con, sql, f"distinct_state_{shard}")
    print(plan.merge_relation_sql)
    # A group whose identities are all NULL has no relation-channel rows, so
    # it is re-anchored to the scalar channel and filled with the SQL NULL
    # counting rule: COUNT(DISTINCT x) over NULL-only input is 0.
    distinct_join_sql = """
        SELECT s.gid,
               COALESCE(d.n_distinct_id, 0) AS n_distinct_id
        FROM (SELECT DISTINCT gid FROM local_state_shard_a
              UNION
              SELECT DISTINCT gid FROM local_state_shard_b) AS s
        LEFT JOIN (
    """ + plan.merge_relation_sql.rstrip(";") + """
        ) AS d ON s.gid = d.gid
        ORDER BY s.gid;
    """
    distinct_result = con.execute(distinct_join_sql).fetchall()
    show(distinct_result)

    section("5. 全局真值：UNION ALL 成完整表后一次性 aggregate")
    con.execute(
        "CREATE TEMP TABLE all_facts AS "
        "SELECT gid, val, obj_id, w FROM shard_a "
        "UNION ALL SELECT gid, val, obj_id, w FROM shard_b"
    )
    truth_measures = [
        m for m in measures
        if m.relation_state is None and m.merge_status is not MergeStatus.NOT_MERGEABLE
    ]
    truth_sql = render_plain_sql("all_facts", GROUP_BY, truth_measures)
    print(truth_sql)
    truth = con.execute(
        """
        SELECT gid,
               COUNT(*) AS cnt_rows,
               COUNT(val) AS n_values,
               SUM(val) AS sum_values,
               AVG(val) AS avg_values,
               CAST(SUM(val * w) AS DOUBLE) / NULLIF(SUM(w), 0) AS wavg_values,
               MIN(val) AS min_value,
               MAX(val) AS max_value,
               COUNT(DISTINCT obj_id) AS n_distinct_id
        FROM all_facts
        GROUP BY gid
        ORDER BY gid
        """
    ).fetchall()
    show(truth)

    section("6. 反例：把局部均值直接求平均（权重丢失，得到错误答案）")
    naive_sql = """
        WITH local_means AS (
            SELECT gid, AVG(val) AS local_avg FROM shard_a GROUP BY gid
            UNION ALL
            SELECT gid, AVG(val) AS local_avg FROM shard_b GROUP BY gid
        )
        SELECT gid, AVG(local_avg) AS naive_avg_of_avgs,
               COUNT(local_avg) AS local_means_used
        FROM local_means
        GROUP BY gid
        ORDER BY gid;
    """
    print(naive_sql)
    show(con.execute(naive_sql))
    print("g1: 朴素法=3.5（(2+5)/2），状态合并法=4.0（(2+4+6)/3，有效值三项）")

    section("7. 只有局部 distinct 计数时：不能宣称精确，只能给区间")
    degraded = [
        build_measure(
            "n_distinct_id", "count_distinct", column="obj_id",
            distinct_mode="counts_only",
        )
    ]
    dplan = render_distributed_plan(SHARDS, GROUP_BY, degraded)
    print(dplan.local_scalar_sql[0])
    for shard, sql in zip(SHARDS, dplan.local_scalar_sql):
        materialize(con, sql, f"deg_state_{shard}")
    deg_merge_sql = dplan.merge_scalar_sql.replace(
        "local_state_", "deg_state_"
    )
    print(deg_merge_sql)
    show(con.execute(deg_merge_sql))
    print("g1 真实 distinct=3 落在 [3,4]；上界 4 正是 id=7 被重复计数的结果。")

    section("8. 普通单表 aggregate 仍生成原来的 SQL（含无法分布式化的 median）")
    plain = render_plain_sql("complete_table", GROUP_BY, measures)
    print(plain)

    section("9. 断言：状态合并结果与全局真值逐项一致")
    scalar_by_gid = {r["gid"]: r for r in scalar_result}
    distinct_by_gid = {r["gid"]: r for r in distinct_result}
    for row in truth:
        gid = row["gid"]
        got = scalar_by_gid[gid]
        for col in ("cnt_rows", "n_values", "sum_values", "min_value", "max_value"):
            assert got[col] == row[col], (gid, col, got[col], row[col])
        for col in ("avg_values", "wavg_values"):
            if row[col] is None:
                assert got[col] is None, (gid, col)
            else:
                assert abs(got[col] - row[col]) < 1e-12, (gid, col)
        assert distinct_by_gid[gid]["n_distinct_id"] == row["n_distinct_id"]
    print("全部标量度量与 distinct 精确计数均与全局 aggregate 一致。")
    g1 = scalar_by_gid["g1"]
    assert g1["avg_values"] == 4.0 and g1["n_values"] == 3
    assert distinct_by_gid["g1"]["n_distinct_id"] == 3
    g3 = scalar_by_gid["g3"]
    assert g3["n_values"] == 0 and g3["avg_values"] is None
    assert distinct_by_gid["g3"]["n_distinct_id"] == 0
    print("场景断言通过：g1 合并均值 4、有效值 3 项；id=7 仅计一次；g3 全 NULL 空组规则正确。")


if __name__ == "__main__":
    main()
