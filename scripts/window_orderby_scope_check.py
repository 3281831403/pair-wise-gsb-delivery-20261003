#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
窗口 ORDER BY 与外层 ORDER BY 名称解析作用域核对（PyPika builder 入口）

背景
----
报表侧计划把“投影别名”统一带进窗口函数的 ORDER BY。本脚本在 PyPika 的真实
builder 入口（SQLLiteQuery / QueryBuilder / AnalyticFunction）上构造可复现案例，
并把生成的 SQL 实际跑在 SQLite 上，回答三个问题：

  1. 窗口内 ORDER BY 与查询外层 ORDER BY 分别在什么作用域解析同一个标识符？
  2. Field / AnalyticFunction / 当前 QueryBuilder 各自从哪里取“名称”？
  3. 若把投影别名一律带进窗口 ORDER BY，哪条业务结果会被改变？

数据设计：tick 表有 ts、tick 两列，两行里两列取值顺序完全相反，从而让
“按 ts 排序”和“按 tick 排序”产生不同的逐行累计。

运行：python scripts/window_orderby_scope_check.py
"""
from __future__ import annotations

import sqlite3
import textwrap

import pypika.analytics as an
from pypika import Field, Order, SQLLiteQuery, Table
from pypika.terms import AnalyticFunction

# --------------------------------------------------------------------------- #
# 0. 环境
# --------------------------------------------------------------------------- #
print("=" * 78)
print("0. 环境")
print("=" * 78)
print("sqlite3 runtime:", sqlite3.sqlite_version)
import pypika

print("pypika path    :", pypika.__file__)

con = sqlite3.connect(":memory:")
cur = con.cursor()

# --------------------------------------------------------------------------- #
# 1. 构造数据：ts 与 tick 反向排列
#    物理行 1: ts=1, tick=200
#    物理行 2: ts=2, tick=100
#    => 按 ts 升序与按 tick 升序是两条相反的访问路径
# --------------------------------------------------------------------------- #
cur.execute("CREATE TABLE tick_data (ts INTEGER, tick INTEGER)")
cur.executemany("INSERT INTO tick_data (ts, tick) VALUES (?, ?)", [(1, 200), (2, 100)])
con.commit()

print()
print("=" * 78)
print("1. 基础数据 tick_data（ts 与 tick 顺序相反）")
print("=" * 78)
for row in cur.execute("SELECT rowid, ts, tick FROM tick_data ORDER BY rowid"):
    print("rowid=%s  ts=%s  tick=%s" % row)

t = Table("tick_data")
f_ts = Field("ts", table=t)
f_tick = Field("tick", table=t)


def show(title: str, sql: str) -> list[tuple]:
    """打印 SQL 并实际执行，返回结果行。"""
    print()
    print("-" * 78)
    print(title)
    print("-" * 78)
    print(textwrap.fill(sql, width=100, subsequent_indent="    "))
    rows = list(cur.execute(sql))
    print("结果列:", " | ".join(d[0] for d in cur.description))
    for r in rows:
        print("       ", r)
    return rows


# --------------------------------------------------------------------------- #
# 2. 查询 A：PyPika 当前默认行为
#    投影 ts AS tick；窗口按【真实字段 ts】逐行累计 tick；外层按投影别名 tick 降序
#    关键：窗口里的 term 是 Field('ts')，与投影别名 'tick' 无关
# --------------------------------------------------------------------------- #
window_by_ts = an.Sum(f_tick).orderby(f_ts).rows(an.Preceding())  # ROWS UNBOUNDED PRECEDING
qA = (
    SQLLiteQuery.from_(t)
    .select(f_ts.as_("tick"), window_by_ts.as_("run_total"))
    .orderby(f_tick.as_("tick"), order=Order.desc)
)
sqlA = qA.get_sql()
rowsA = show("查询 A（PyPika 默认）：窗口 ORDER BY ts，外层 ORDER BY 投影别名 tick DESC", sqlA)

# --------------------------------------------------------------------------- #
# 3. 查询 B：只在窗口内把排序键改成 tick（对照，模拟“别名带进窗口”）
#    外层保持不变。此时 OVER(ORDER BY tick) 中的 tick 在 SQLite 里先命中投影别名，
#    即按 ts 的值排序 —— 累计口径随之改变。
# --------------------------------------------------------------------------- #
window_by_tick = an.Sum(f_tick).orderby(f_tick).rows(an.Preceding())
qB = (
    SQLLiteQuery.from_(t)
    .select(f_ts.as_("tick"), window_by_tick.as_("run_total"))
    .orderby(f_tick.as_("tick"), order=Order.desc)
)
sqlB = qB.get_sql()
rowsB = show("查询 B（对照）：窗口 ORDER BY tick（同名投影别名），外层不变", sqlB)

# B 的控制组：同样写 OVER(ORDER BY tick)，但投影【不取 tick 别名】。
# 没有别名冲突后，tick 只能解析到真实输入列 -> 累计口径与 B 不同，证明 B 里
# tick 的指向确实被投影别名改写，而不是 tick 这个名字天生指向某一列。
sqlB_ctrl = (
    'SELECT "ts","tick", SUM("tick") OVER(ORDER BY "tick" ROWS UNBOUNDED PRECEDING) "run_total" '
    'FROM "tick_data"'
)
rowsB_ctrl = show("查询 B 控制组：窗口仍写 tick，但投影无 tick 别名 -> 解析到真实 tick 列", sqlB_ctrl)

# --------------------------------------------------------------------------- #
# 4. 查询 C：把 A 的输出作为派生表，新一层窗口按派生表【暴露出来的 tick】排序
#    此时派生表只有 tick / run_total 两列，tick 是合法的输入列名（其值来自原 ts）。
# --------------------------------------------------------------------------- #
derived = qA.as_("d")
d_tick = Field("tick", table=derived)
d_total = Field("run_total", table=derived)
window_outer = an.Sum(d_total).orderby(d_tick).rows(an.Preceding())
qC = (
    SQLLiteQuery.from_(derived)
    .select(d_tick, d_total, window_outer.as_("outer_running"))
)
sqlC = qC.get_sql()
rowsC = show("查询 C（派生表）：外层窗口 ORDER BY 派生表暴露的 tick（合法输入列）", sqlC)

# 4b. 反例：在新一层窗口里写一个派生表并不暴露的名字 ts —— 必须报错
sqlC_bad = sqlC.replace("ORDER BY \"d\".\"tick\"", "ORDER BY \"d\".\"ts\"", 1)
print()
print("-" * 78)
print("查询 C 反例：新层窗口引用派生表未暴露的 ts（预期 SQLite 报错）")
print("-" * 78)
print(textwrap.fill(sqlC_bad, width=100, subsequent_indent="    "))
try:
    cur.execute(sqlC_bad).fetchall()
    c_bad_error = None
    print("意外：查询竟然成功（不应发生）")
except sqlite3.Error as exc:
    c_bad_error = str(exc)
    print("SQLite 报错 ->", c_bad_error)

# --------------------------------------------------------------------------- #
# 5. builder 内部名称来源追踪（不执行 SQL，只看对象与渲染分支）
# --------------------------------------------------------------------------- #
print()
print("=" * 78)
print("5. builder 内部名称来源追踪")
print("=" * 78)

proj_field = f_ts.as_("tick")  # 投影项：name=ts, alias=tick
outer_key = f_tick.as_("tick")  # 外层排序项：name=tick, alias=tick

print("投影 Field            : name=%r alias=%r" % (proj_field.name, proj_field.alias))
print("外层排序 Field        : name=%r alias=%r" % (outer_key.name, outer_key.alias))
print("窗口函数类型          : %s" % type(window_by_ts).__name__)
print("窗口 _orderbys 原始项 :", [(type(x).__name__, getattr(x, "name", None), o) for x, o in window_by_ts._orderbys])
print("窗口键 .get_sql()     :", window_by_ts._orderbys[0][0].get_sql())
print("QueryBuilder._selects :", [(type(s).__name__, getattr(s, "name", None), s.alias) for s in qA._selects])
print("QueryBuilder._orderbys:", [(type(x).__name__, getattr(x, "name", None), x.alias, o and o.value) for x, o in qA._orderbys])

# 直接调用两个不同的 ORDER BY 渲染入口，证明分支差异
print()
print("AnalyticFunction._orderby_field（窗口入口，不看投影别名）:")
print("   ", window_by_ts._orderby_field(window_by_ts._orderbys[0][0], None))
print("QueryBuilder._orderby_sql（外层入口，命中投影别名即替换）:")
print("   ", qA._orderby_sql())

# 演示“如果报表层把投影别名塞进窗口键对象”会渲染出什么
poisoned = Field("tick", table=t)  # name 直接改成投影别名 tick
poisoned_window = an.Sum(f_tick).orderby(poisoned).rows(an.Preceding())
print()
print("模拟统一规则后窗口渲染:", poisoned_window.get_function_sql())

# --------------------------------------------------------------------------- #
# 6. 位置排序入口（ORDER BY 1）与真实字段引用的解析范围对照
# --------------------------------------------------------------------------- #
qPos = (
    SQLLiteQuery.from_(t)
    .select(f_ts.as_("tick"), window_by_ts.as_("run_total"))
    .orderby(1, order=Order.desc)
)
sqlPos = qPos.get_sql()
rowsPos = show("查询 D：外层位置排序 ORDER BY 1（按第 1 个投影列，即别名 tick 的值）", sqlPos)

# 窗口内放整数位置：
#  - 与 QueryBuilder.orderby 不同，AnalyticFunction.orderby 不做 wrap_constant，
#    裸 int 被原样存进 _orderbys，渲染时直接 int.get_sql() -> AttributeError
pos_window = an.Sum(f_tick).orderby(1).rows(an.Preceding())
qWinPos = SQLLiteQuery.from_(t).select(f_ts.as_("tick"), pos_window.as_("run_total"))
print()
print("-" * 78)
print("查询 E：窗口内放整数 1 —— 窗口入口不包装常量，构建期即失败")
print("-" * 78)
try:
    sqlWinPos = qWinPos.get_sql()
    win_pos_build_error = None
    print("意外构建成功:", sqlWinPos)
except AttributeError as exc:
    win_pos_build_error = "%s: %s" % (type(exc).__name__, exc)
    print("PyPika 构建报错 ->", win_pos_build_error)

# 手工包成 ValueWrapper 才能渲染出 OVER(ORDER BY 1)；在 SQLite 里 1 是常量而非列位置
from pypika.terms import ValueWrapper  # noqa: E402

pos_window_vw = an.Sum(f_tick).orderby(ValueWrapper(1)).rows(an.Preceding())
qWinPosVW = SQLLiteQuery.from_(t).select(f_ts.as_("tick"), pos_window_vw.as_("run_total"))
sqlWinPosVW = qWinPosVW.get_sql()
print()
print("手工 ValueWrapper(1) 才能渲染:")
print(textwrap.fill(sqlWinPosVW, width=100, subsequent_indent="    "))
try:
    rowsWinPos = list(cur.execute(sqlWinPosVW))
    for r in rowsWinPos:
        print("        ", r, " <- 1 是常量，排序键对所有行相同，按物理行累计，而非按第 1 列")
    win_pos_error = None
except sqlite3.Error as exc:
    win_pos_error = str(exc)
    print("SQLite 报错 ->", win_pos_error)

# --------------------------------------------------------------------------- #
# 7. 名称解析的两个旁证
# --------------------------------------------------------------------------- #
# 7a. 外层 ORDER BY 一个【没有别名】的 Field('ts')：SQLite 仍解析到输出列名 tick
q7a = (
    SQLLiteQuery.from_(t)
    .select(f_ts.as_("tick"), window_by_ts.as_("run_total"))
    .orderby(f_ts, order=Order.desc)  # 无 alias，PyPika 渲染 ORDER BY "ts"
)
rows7a = show("旁证 7a：外层 ORDER BY 裸 ts（无别名）—— SQLite 仍按输出列 tick 的值排序", q7a.get_sql())

# 7b. 窗口内直接写裸 tick 的手工 SQL（等价查询 B 的解析路径，单独证明作用域）
sql7b = (
    'SELECT "ts" "tick", SUM("tick") OVER(ORDER BY "tick" ROWS UNBOUNDED PRECEDING) "run_total" '
    'FROM "tick_data" ORDER BY "tick" DESC'
)
rows7b = show("旁证 7b：与 B 相同的 SQL 文本，单独确认 OVER(ORDER BY tick) 命中投影别名", sql7b)

# --------------------------------------------------------------------------- #
# 8. 自动核对：把“受影响的业务结果”固化为断言
# --------------------------------------------------------------------------- #
print()
print("=" * 78)
print("8. 自动核对断言")
print("=" * 78)

# A 按 ts(1,2) 累计 tick(200,100)：累计值 200, 300；外层按 tick(=ts) 降序 -> 行 (2,300),(1,200)
assert rowsA == [(2, 300), (1, 200)], rowsA
# B 窗口按 tick(200,100) 升序：先 tick=100(ts=2) 累计 100，再 tick=200(ts=1) 累计 300
assert rowsB == [(2, 100), (1, 300)], rowsB
# A 与 B 的累计列在同一输出键 (tick=1/2) 下必然不同 —— 这就是被改变的业务结果
totalsA = dict(rowsA)
totalsB = dict(rowsB)
assert totalsA != totalsB and totalsA[1] != totalsB[1] and totalsA[2] != totalsB[2]
# 派生表窗口里的 tick 合法：新累计按暴露列 tick(=原 ts) 升序
assert rowsC == [(1, 200, 200), (2, 300, 500)], rowsC
assert c_bad_error is not None  # 引用未暴露的 ts 必须失败
# 位置排序与外层字段/别名排序结果一致（都按第 1 输出列降序）
assert rowsPos == rowsA, (rowsPos, rowsA)
# 窗口入口对裸整数不做包装，构建即失败
assert win_pos_build_error is not None
# 手工 ValueWrapper 生成的 OVER(ORDER BY 1) 不报错，但按物理行累计（常量排序键）
assert rowsWinPos == [(1, 200), (2, 300)], rowsWinPos
# 7a 与 A 同序（外层裸 ts 也被 SQLite 当作输出列名）
assert rows7a == rowsA, (rows7a, rowsA)
assert rows7b == rowsB

# B 控制组：无别名时窗口 tick 指向真实 tick 列，按 ts 取累计应与 B（别名指向 ts）不同
ctrl_by_ts = {ts: total for ts, _tick, total in rowsB_ctrl}
assert ctrl_by_ts == {2: 100, 1: 300}, ctrl_by_ts  # 与 B 的累计口径相同（都按真实 tick 排序）
assert ctrl_by_ts != totalsA  # 但与按 ts 的 A 不同，坐实别名改变指向

print("全部断言通过：")
print("  A 累计(按ts)  :", totalsA)
print("  B 累计(按tick):", totalsB)
print("  差异行        : ts=1 -> %s vs %s ; ts=2 -> %s vs %s"
      % (totalsA[1], totalsB[1], totalsA[2], totalsB[2]))
print("  C 派生表窗口  :", rowsC)
print("  C 反例报错    :", c_bad_error)
print("  窗口裸 int 构建:", win_pos_build_error)
print("  窗口常量1执行 :", win_pos_error or "未报错（按常量排序，退化为按物理行累计）")
con.close()
print()
print("核对完成。")
