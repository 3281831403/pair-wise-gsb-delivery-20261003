# PairSplitFIFO — 成对列拆分部件 (PyXHDL)

采样口把相邻两个工位的结果打包成一个宽字 `WDATA`（低半字给左工位、高半字
给右工位）。本部件按“对”的次序接纳宽字，存入**一份**共享存储，再让左右两个
读口用各自独立的读使能在不同拍取走自己的半字。

## 接口

| 信号 | 方向 | 含义 |
| --- | --- | --- |
| `CLK`, `RST_N` | in | 单时钟、同步低有效复位 |
| `WUP`, `WDATA` | in | 写使能与打包宽字（`2*width` 位） |
| `LUP`, `RUP` | in | 左/右独立读使能（pop） |
| `FLUSH` | in | 清空所有在途对并复位指针 |
| `LDOUT`, `RDOUT` | out | 左/右半字，FWFT，停顿时保持 |
| `LVALID`, `RVALID` | out | 各读口当前半字有效 |
| `WFULL`, `WSPACE` | out | 满标志与真实空闲槽数（明确背压） |
| `TRUNC` | out | 清空时若恰好一个半字已读、另一个仍等待，则置 1 |

## 设计要点

- **单份存储，不复制成四块**：`mem[depth]` 每个槽存一个完整宽字，左右口分别用
  自己的读指针取低/高半字。
- **N+1 位计数器**：`wcnt/lcnt/rcnt` 比存储地址宽 1 位，低位寻址、高位区分空/满
  与回绕，全程无组合锁存（输出均为 `assign`，时序只有两个 `always_ff`）。
- **独立读、不重复消费**：`lpop = LUP & LVALID`、`rpop = RUP & RVALID`，某侧无效
  时使能被忽略，读指针不动，已取走的半字不会再次出现。
- **真实可用空间**：一个槽在两侧都越过后才释放。占用量取慢侧的环形落后距离
  `max(wcnt-lcnt, wcnt-rcnt)`，故 `WSPACE = depth - max_lag` 组合得到；一侧长停
  时发送方看到的空间会如实收缩，同拍取走一对的两个半字只释放一个槽。
- **按接纳事件计数**：次序由计数器保证，与数据值无关；两个半字反复相同也逐对
  独立计数。
- **截断可见**：`FLUSH` 当拍若 `lcnt != rcnt`（恰好一侧消费过），下一拍 `TRUNC=1`，
  同时三个计数器归零、全部槽释放。
- **全速吞吐**：两端持续可读时每拍接纳一对，稳态至多一个槽在途，固定小深度即可。

## 文件

- `pair_split_fifo.py`：接口 `PairSplitIfc` 与实体 `PairSplitFifo`。
- `ref_model.py`：与 RTL 同方程的周期级 Python 参考模型。
- `test_pair_split.py`：三个指定场景 + 背压/截断/重复值/随机压力回放，带独立黄金
  检查器断言。
- `pair_split_tb.py`：PyXHDL `INIT_PROCESS` 回放实体（可生成 HDL 测试台）。
- `rtl_structure_check.py`：对生成的 SystemVerilog 做单存储/无锁存/端口结构检查。
- `pair_split_fifo.sv` / `pair_split_fifo.vhd`：生成产物。

## 运行

```shell
python pair_split/test_pair_split.py          # 功能回放（无需 HDL 仿真器）
python pair_split/rtl_structure_check.py      # RTL 结构检查
make -C pair_split sv vhdl                    # 重新生成 Verilog / VHDL
```

本环境没有 verilator/ghdl 等 HDL 仿真器，因此功能正确性由周期级参考模型的强断言
场景与上万周期随机化回放保证，RTL 结构由生成产物的文本/结构断言保证。
