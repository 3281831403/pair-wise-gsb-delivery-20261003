# 窗口 ORDER BY 与外层 ORDER BY 的名称解析作用域核对

- 日期：2026-12-01
- 基线：kayak/pypika @ ee24d1c6fe29e4aade9d87784f9f8a94931aa02b
- 运行环境：Python 3.12.14 / SQLite 3.53.1（标准库 `sqlite3`，无外部依赖）
- 复现脚本：`scripts/window_orderby_scope_check.py`
- 运行留痕：`scripts/window_orderby_scope_check.output.txt`
- 复现命令：`.venv\Scripts\python.exe scripts\window_orderby_scope_check.py`（脚本末尾有断言，全部通过才退出 0）

## 1. 要回答的问题

报表侧计划把**投影别名统一带进窗口函数的 ORDER BY**。本核对在 PyPika 的真实 builder
入口构造案例并实际执行 SQLite，确认：

1. 窗口内 ORDER BY 与查询外层 ORDER BY 在什么作用域解析同一个表达式；
2. `Field`、窗口函数、当前 `QueryBuilder` 各自从哪里取“名称”；
3. 把投影名一律带进窗口后，哪条业务结果会变。

## 2. 数据：ts 与 tick 反向排列

| rowid | ts | tick |
|------:|---:|-----:|
| 1 | 1 | 200 |
| 2 | 2 | 100 |

按 `ts` 升序与按 `tick` 升序是两条相反的访问路径，因此“窗口按谁排序”会产生
**不同的逐行累计**，而不只是输出顺序差异。

## 3. 三条实际 SQL 与结果（均在同一脚本中真实执行）

### 查询 A —— PyPika 当前默认行为（业务基线）

投影 `ts AS tick`；窗口按**真实字段 ts** 逐行累计 `tick`（`ROWS UNBOUNDED PRECEDING`）；
外层按投影别名 `tick` 降序。

```sql
SELECT "ts" "tick",
       SUM("tick") OVER(ORDER BY "ts" ROWS UNBOUNDED PRECEDING) "run_total"
FROM "tick_data"
ORDER BY "tick" DESC
```

| 输出 tick | run_total | 说明 |
|----------:|----------:|------|
| 2 | 300 | 窗口按 ts：先 ts=1 累计 200，再 ts=2 累计 300；外层按 tick(=ts) 降序 |
| 1 | 200 | |

### 查询 B —— 只把窗口排序键改成 tick（对照，模拟“别名带进窗口”）

```sql
SELECT "ts" "tick",
       SUM("tick") OVER(ORDER BY "tick" ROWS UNBOUNDED PRECEDING) "run_total"
FROM "tick_data"
ORDER BY "tick" DESC
```

| 输出 tick | run_total | 说明 |
|----------:|----------:|------|
| 2 | **100** | 窗口里的 `tick` 命中投影别名（值=ts）：先 ts=2/tick=100 累计 100 |
| 1 | **300** | 再 ts=1/tick=200 累计 300 |

**B 控制组**（同样写 `OVER(ORDER BY "tick")`，但投影不取 `tick` 别名）：

```sql
SELECT "ts","tick", SUM("tick") OVER(ORDER BY "tick" ROWS UNBOUNDED PRECEDING) "run_total"
FROM "tick_data"
-- 结果 (ts=2, tick=100, total=100), (ts=1, tick=200, total=300)
```

没有别名冲突时 `tick` 解析到**真实输入列**，累计口径与 A 不同、与 B 相同。
这坐实了：B 中 `tick` 的指向是被**投影别名**改写的，而不是该名字天然指向某列。

> 受影响的业务结果：同一输出键下逐行累计 `run_total` 全部改变——
> ts=1：200（A）→ 300（B）；ts=2：300（A）→ 100（B）。外层输出顺序两者一致，
> 问题只发生在窗口计算口径，单看最终行序发现不了。

### 查询 C —— 把 A 的输出作为派生表，新层窗口按派生表暴露的 tick 排序

```sql
SELECT "d"."tick", "d"."run_total",
       SUM("d"."run_total") OVER(ORDER BY "d"."tick" ROWS UNBOUNDED PRECEDING) "outer_running"
FROM (
    SELECT "ts" "tick",
           SUM("tick") OVER(ORDER BY "ts" ROWS UNBOUNDED PRECEDING) "run_total"
    FROM "tick_data"
    ORDER BY "tick" DESC
) "d"
```

| tick | run_total | outer_running |
|-----:|----------:|--------------:|
| 1 | 200 | 200 |
| 2 | 300 | 500 |

- 这里窗口写 `tick` 是**合法输入引用**：派生表 `d` 对外只暴露 `tick`、`run_total`
  两列，`tick` 就是这一层的真实列名（其值来自内层的 `ts`）。
- 反例：把新层窗口键改成派生表未暴露的 `d.ts`，SQLite 直接报错
  `no such column: d.ts`。

**结论：窗口里写 `tick` 何时合法、何时指向另一列，取决于该窗口所在查询层级的
FROM 输入，而不是全局名字。** 基表层（A/B）窗口的输入是原始表，`tick` 本应指向
真实 tick 列；投影别名让裸 `tick` 在同层被 SQLite 改道到投影表达式。派生表层（C）
窗口的输入只有派生列，`tick` 才是它的本名列。

## 4. builder 内部名称来源追踪（源码级）

| 角色 | 名称来源 | 关键代码 |
|------|----------|----------|
| `Field` | 列名恒取 `self.name`（`terms.py:774` `format_quotes(self.name, ...)`）；`self.alias` 只在 `with_alias=True` 的 SELECT 输出时拼到后面（`terms.py:784-786`） | `pypika/terms.py:738-787` |
| 窗口函数 `AnalyticFunction` | `_orderby_field` 直接 `field.get_sql(**kwargs)`，**从不查询外层 `_selects`/别名**；`over()/orderby()` 仅把 term 原样存入 `_orderbys`（`terms.py:1707-1710`），且不做 `wrap_constant` | `pypika/terms.py:1702-1737` |
| 当前查询 `QueryBuilder` | 外层 `_orderby_sql` 先取 `selected_aliases = {s.alias for s in self._selects}`，排序 Field 的 `alias` 命中即渲染别名，否则才 `field.get_sql()` | `pypika/queries.py:1573-1603` |
| SELECT 投影 | `_select_sql` 对每个 term 调 `get_sql(with_alias=True, ...)`，输出 `表达式 别名` | `pypika/queries.py:1464-1468` |
| 入口 `orderby` | 字符串转 `Field`，其它走 `wrap_constant`（所以外层整数 1 能被包装） | `pypika/queries.py:1080-1085` |

脚本第 5 节的实测对象快照：

```
投影 Field            : name='ts' alias='tick'
外层排序 Field        : name='tick' alias='tick'
窗口 _orderbys 原始项 : [('Field', 'ts', None)]
窗口键 .get_sql()     : ts
AnalyticFunction 入口 : ts            （不看投影别名）
QueryBuilder 入口     : ORDER BY tick DESC （命中投影别名后替换）
模拟统一规则后窗口    : SUM(tick) OVER(ORDER BY tick ROWS UNBOUNDED PRECEDING)
```

GROUP BY 走与外层 ORDER BY 同类的“别名命中替换”逻辑（`queries.py:1538-1571`，
受 `groupby_alias` 控制，Oracle/MSSQL 方言会关闭它）；但**窗口 ORDER BY 没有任何
对应的 alias 开关**，`dialects.py` 中也没有 `orderby_alias` 覆写，默认对所有方言生效
的只有外层入口。现有分析函数测试（`test_analytic_queries.py` 中
`OVER(ORDER BY "date")` 等）也固化了“窗口只认真实字段名”这一行为。

## 5. SQLite 侧的作用域规则（实证，非仅文档推断）

1. 外层 `ORDER BY` 是**输出列作用域**：裸 `ts`、别名 `tick`、位置 `1` 都按投影结果
   排序。旁证 7a 中 `ORDER BY "ts" DESC`（投影已把 ts 改名为 tick）仍按输出列 tick
   的值排序，与 A 同序。
2. 窗口 `OVER(ORDER BY ...)` 是 **FROM 输入行作用域**：裸标识符先在输入列中解析；
   当输入列与投影别名同名（B），SQLite 让投影表达式赢，`tick` 被改道到 `ts` 的值；
   去掉同名别名（B 控制组）后回到真实 tick 列。
3. 派生表（C）的窗口只能看到派生表暴露的列：`d.tick` 合法，`d.ts` 报
   `no such column`。

## 6. 位置排序入口与真实字段引用的解析范围对照

| 入口 | PyPika 行为 | SQLite 解析范围 | 实测 |
|------|-------------|-----------------|------|
| 外层 `orderby(1)` | `wrap_constant(1)` → `ORDER BY 1 DESC` | **列位置**：第 1 个投影列（=别名 tick 的值） | 查询 D，结果与 A 完全一致 |
| 窗口 `.orderby(1)` | **不包装常量**，裸 int 进 `_orderbys`，渲染期 `int.get_sql()` 抛 `AttributeError` | —— | 构建即失败 |
| 窗口 `.orderby(ValueWrapper(1))` | 手工包装后渲染 `OVER(ORDER BY 1 ...)` | **常量**而非列位置：排序键对所有行相同，按物理行累计，与 `ORDER BY ts` 口径不同 | (1,200),(2,300)，依赖物理顺序 |

即：位置语义只存在于外层 ORDER BY；窗口 ORDER BY 里数字永远不是“第 N 列”，
要么构建失败，要么被当作与列无关的常量。

## 7. 对“统一把投影名带进窗口”规则的结论与建议

**不能无条件接受该规则。** 证据链：

1. 当前 PyPika 架构刻意让两个入口作用域不同：窗口序列化发生在 `Term` 层，拿不到
   `QueryBuilder._selects`；外层 ORDER BY 在 builder 层，能看到投影别名集合。
2. 本案例中统一改名会把窗口排序键从真实 `ts` 改道到投影表达式，逐行累计
   `run_total` 两行全部改变（200/300 → 300/100），而外层行序不变，属于静默的口径错误。
3. 风险具有隐蔽性：仅当投影别名与某个真实输入列同名时才触发（本案例正是
   `ts AS tick` 撞上真实 `tick` 列）；不同名时 SQLite 可能报
   `no such column`（容易发现），同名时则安静地算错（最难发现）。
4. 派生表场景（C）说明窗口引用“投影名”本身并非总是错——当该名字就是这一层
   FROM 的真实列名时合法。因此规则应按**层级/输入**区分，而不是全局统一。

给维护者的可选判定口径：

- **建议默认拒绝**：在基表查询的窗口 ORDER BY 中注入仅存在于 SELECT 别名列表、
  且与 FROM 真实列同名的名字；保持现状（窗口只渲染 `Field.name`）。
- 若业务确实需要“按投影表达式排序窗口”，应显式包一层派生表（如查询 C），让该名字
  成为新层级的合法输入列，而不是在同层依赖 SQLite 的别名改道。
- 若要在库内实现该规则，正确位置是 `QueryBuilder.get_sql()` 组装期（此时能同时
  看到 `_selects` 与分析函数），而不是 `AnalyticFunction._orderby_field`；并且必须
  增加开关（参照 `groupby_alias` 的方言级开关模式），默认关闭，避免改变现有方言行为。
- 不要把外层的位置排序（`ORDER BY 1`）经验套到窗口：窗口入口既不包装整数，
  SQLite 也不把窗口内整数解释为列位置。

## 8. 附：脚本内置断言（任一不满足即非零退出）

- A == `[(2,300),(1,200)]`，B == `[(2,100),(1,300)]`，两者同键累计值全部不同；
- B 控制组按真实 tick 列累计，与 B 同口径、与 A 不同；
- C == `[(1,200,200),(2,300,500)]`，C 反例必须出现 `no such column: d.ts`；
- 外层 `ORDER BY 1` 与 A 同结果；窗口裸 int 必须 `AttributeError`；
  `ValueWrapper(1)` 窗口查询按物理行累计；
- 旁证 7a/7b 分别复现外层输出列作用域与窗口别名改道。
