# batch_progress 本地诊断（SQLite）

运行：`ruby -I lib diag/batch_progress_diagnosis.rb`

三层各自观测：
- **业务逻辑批**：`Widget.import(..., batch_size: N, batch_progress: proc)` 的 proc 参数
  `(import_size, batches, current_batch, duration)`，在每次 `conn.insert_many` 返回**之后**触发
  （import.rb:720-736）。
- **adapter 发出的 SQL**：订阅 `sql.active_record`，逐条 INSERT 数 VALUES 元组，并记录
  BEGIN/COMMIT/ROLLBACK/SAVEPOINT。
- **数据库真正留下的行**：场景结束后 `Widget.count`。

## 关键机制

SQLite adapter 的 `insert_many`（adapters/sqlite3_adapter.rb:38-47）会把一个业务批再按
`SQLITE_LIMIT_COMPOUND_SELECT = 500` 拆成多条 INSERT，并包在 `transaction(requires_new: true)` 里。
所以 batch_size=501 时：**1 次业务批 → 2 条 INSERT（500+1）→ 1 次 batch_progress**——
这就是"回调一次却出现两条 INSERT"的来源。

## 场景结果（501 行输入）

| 场景 | batch_size | 末行撞唯一键 | 外层事务 | progress 回调 | SQL | num_inserts | 落库行数 |
|---|---|---|---|---|---|---|---|
| A | 501 | 否 | 无 | 1 次 (1/1) | INSERT 500 + INSERT 1，同一事务 | 2 | 501 |
| B | 501 | 是 | 无 | **0 次** | INSERT 500 + INSERT 1 → ROLLBACK | 异常 RecordNotUnique | 0 |
| C | 400 | 否 | 无 | 2 次 (1/2, 2/2) | INSERT 400、INSERT 101，两个独立事务 | 2 | 501 |
| D | 400 | 是 | 有（回滚） | 1 次 (1/2) | INSERT 400 后 SAVEPOINT 内 INSERT 101 失败 → 全部 ROLLBACK | 异常 | 0 |
| E | 400 | 是 | 无 | 1 次 (1/2) | INSERT 400 已 COMMIT；INSERT 101 单独 ROLLBACK | 异常 | **400** |

## 看似进度相同、实际覆盖不同 SQL/事务阶段的调用

1. **A vs C**：都返回 `num_inserts=2`、都落库 501 行。但 A 是 1 个业务批被 adapter 拆成
   2 条 SQL（1 个事务、1 次回调）；C 是 2 个业务批各 1 条 SQL（2 个事务、2 次回调）。
   SQLite 的 `num_inserts` 数的是 **INSERT 语句条数**而非行数，两个语义撞在一起。
2. **D vs E**：batch_progress 记录完全相同（1 次回调，current_batch=1/2），异常也相同。
   但 E 的批 1 已经 COMMIT（落库 400），D 的批 1 随外层事务 ROLLBACK（落库 0）。
   **progress 回调发生在 `insert_many` 返回后、外层事务提交前**，它只证明"这批 SQL 执行完"，
   不证明"这批行已持久化"。监控若把回调当写入进度，D 类场景会虚报 400 行。
3. **A vs B**：同一业务批（501）。B 中批内第 2 条 INSERT 失败导致整个 `insert_many`
   事务回滚、异常上抛，**progress 一次都没触发**——"没有进度事件"≠"没有 SQL 发生"，
   曾有 500 行在事务里进过一次。
4. **回调粒度 ≠ SQL 粒度**：batch_progress 按业务批（`values_sql.each_slice(batch_size)`）触发，
   对 SQLite 而言一个回调最多对应 ceil(batch_size/500) 条 INSERT。batch_size ≤ 500 时才是 1:1。

## 监控建议

- 不要把 batch_progress 当 SQLite 写入进度；用它做"业务批完成"信号即可。
- 真实落库进度以 `sql.active_record` 的 INSERT（按 VALUES 元组数计行）+ 事务边界事件为准。
- 失败语义要看是否有外层事务：无外层事务时前面批次已提交（部分写入），有外层事务时全部回滚，
  但两种情况下已发出的 progress 回调一模一样。
