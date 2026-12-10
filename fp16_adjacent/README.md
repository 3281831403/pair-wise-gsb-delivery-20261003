# FP16 Adjacent Code Walker

可综合的 IEEE-754 binary16（半精度）相邻编码移动器。输入一个 16 位编码和方向，输出该编码在指定方向上的相邻可表示编码及显式状态。

## 语义

方向定义：

- `s_dir = 1`：向 `+∞` 方向移动（数值增大）。
- `s_dir = 0`：向 `-∞` 方向移动（数值减小）。

可比编码被组织成一条连续的秩序列：

```text
-Inf 0xFC00 ... -0 0x8000 | +0 0x0000 ... +Inf 0x7C00
```

秩变换只有 16 位加减和二选一：

```text
sign = 0: rank = 0x8000 + code
sign = 1: rank = 0xFFFF - code
next_rank = rank + 1 (up) / rank - 1 (down)
code = next_rank - 0x8000 (rank >= 0x8000)
code = 0xFFFF - next_rank (rank < 0x8000)
```

该顺序把两个带符号零保留为不同的相邻编码节点，因此波形可以按比特和方向区分 `0x0000` 与 `0x8000`；十进制台架即使都显示为 `0`，RTL 编码和状态也不会合并。

关键接点均由同一秩运算覆盖：

| 输入 | 方向 | 输出 | 状态 | 含义 |
| --- | --- | --- | --- | --- |
| `0x0000` (`+0`) | up | `0x0001` | `0` | `+0` 到最小正次正规数 |
| `0x0000` (`+0`) | down | `0x8000` (`-0`) | `0` | 正向零跨到负向零编码 |
| `0x8000` (`-0`) | up | `0x0000` (`+0`) | `0` | 负向零跨到正向零编码 |
| `0x8000` (`-0`) | down | `0x8001` | `0` | `-0` 到最小负次正规数 |
| `0x03FF` | up | `0x0400` | `0` | 最大正次正规数到最小正正规数 |
| `0x0400` | down | `0x03FF` | `0` | 反向跨正规/次正规接点 |
| `0x8400` | up | `0x83FF` | `0` | 最小负正规数到最大负次正规数 |
| `0x83FF` | down | `0x8400` | `0` | 负侧反向跨接点 |
| `0x7BFF` | up | `0x7C00` | `0` | 最大正有限数到 `+Inf` |
| `0x7C00` | down | `0x7BFF` | `0` | `+Inf` 回到最大正有限数 |
| `0xFBFF` | down | `0xFC00` | `0` | 最大负有限数到 `-Inf` |
| `0xFC00` | up | `0xFBFF` | `0` | `-Inf` 回到最大负有限数 |
| `0x7C00` / `0xFC00` | 继续向外 | 原编码 | `1` | `AT_END`，端点保持原始载荷 |
| 任意 NaN（指数全 1、尾数非 0） | 任意 | 原编码 | `2` | `UNORDERED`，保留全部 NaN 载荷 |

状态编码：

```text
2'd0 = FP16_STATUS_OK
2'd1 = FP16_STATUS_AT_END      # ±Inf 向序列外移动
2'd2 = FP16_STATUS_UNORDERED   # NaN
```

## 接口

顶层流式模块为 `fp16_adjacent`，位于 `fp16_adjacent/fp16_adjacent.sv`：

| 端口 | 方向 | 位宽 | 说明 |
| --- | --- | --- | --- |
| `clk` | input | 1 | 时钟 |
| `rst_n` | input | 1 | 异步低有效复位 |
| `s_valid` | input | 1 | 上游请求有效 |
| `s_ready` | output | 1 | 本模块可接收请求 |
| `s_code` | input | 16 | binary16 输入编码 |
| `s_dir` | input | 1 | `1` 向 `+∞`，`0` 向 `-∞` |
| `m_valid` | output | 1 | 输出编码/状态有效 |
| `m_ready` | input | 1 | 下游可接收 |
| `m_code` | output | 16 | 相邻编码或保持的原始载荷 |
| `m_status` | output | 2 | 上述状态 |

内部还有纯组合核 `fp16_adjacent_core`，可直接实例化用于组合逻辑检查。

## 时序与反压

- 默认 `PIPELINE_STAGES=3`，请求按 `valid/ready` 握手进入，稳定发送时每拍接收一个请求。
- 无反压时，从输入握手到输出握手为固定 3 拍延迟；方向逐拍改变不影响延迟。
- 输出寄存器、`m_status` 和 `m_valid` 同拍更新。
- 当 `m_valid=1` 且 `m_ready=0` 时，整条流水线保持，`s_ready=0`；当前 `m_code/m_status` 稳定，后续输入不会移位当前结果。
- 所有时序逻辑均在时钟沿/异步复位中赋值；组合核使用完整默认值，Yosys 检查未发现 `$dlatch`。
- 综合规模为 9 个向量寄存器组（共 57 个触发器）加少量 16 位加法、减法、比较和多路器，明显小于同精度普通浮点加法器所需的指数/尾数路径。

## 文件

- `fp16_adjacent.sv`：可综合 RTL，包含组合核和三级流式包装器。
- `tb_fp16_adjacent.sv`：Icarus 台架，读取全量向量并执行：
  - 全部 `65536 × 2 = 131072` 个编码/方向组合的组合核核对；
  - 全部 131072 个请求的每拍全速率流式顺序核对，方向按 `0,1,0,1,...` 逐拍交替；
  - 输出持续阻塞 12 拍的稳定性检查；
  - 128 笔带规则多周期反压的随机/边界事务记分板。
- `fp16_adjacent_ref.py`：零依赖 Python 金模型、全量不变量自测和向量生成器。
- `test_fp16_adjacent_ref.py`：13 个 pytest 用例。
- `run_checks.ps1`：一键运行 Python 测试、向量生成、RTL 编译、仿真和 Yosys 检查。
- `sim/make_patched_vvp.py`：本受限环境中 Icarus 运行时路径问题的工作区副本补丁，不修改工具链。

## 验证

在仓库根目录运行：

```powershell
.\.venv\Scripts\python.exe -m pytest fp16_adjacent\test_fp16_adjacent_ref.py -q
.\fp16_adjacent\run_checks.ps1
```

最近一次一键结果：

```text
13 passed
Loaded 131072 golden vectors
Core exhaustive check complete
Full-rate stream check complete: accepts=131072 outputs=131072
Output-backpressure stability check complete
Random backpressure scoreboard check complete: 128 transactions
TB_RESULT errors=0 stream=131072/131072
TB PASS
ALL FP16 ADJACENT CHECKS PASSED
```

Yosys `proc; opt; memory; opt; stat` 成功，统计中没有 `$dlatch`；顶层为 9 个 `$adffe` 向量寄存器组和 1 个 `fp16_adjacent_core` 子模块。

需要保留阻塞阶段波形时运行：

```powershell
.\fp16_adjacent\run_checks.ps1 -DumpWave
```

波形写入 `fp16_adjacent/sim/build/fp16_adjacent_hold.vcd`，包含 `-0 (0x8000) + up -> +0 (0x0000)` 以及下游不 ready 期间输出保持的过程。

## 本机 Icarus 说明

当前 OSS CAD Suite 的 `iverilog` 驱动把前缀硬编码为 `/yosyshq`，直接调用会在拉起 `ivlpp/ivl` 时报路径错误；其 `vvp` 运行时还会在受限 `F:` 路径上调用 `GetShortPathNameA` 并得到 `ERROR_ACCESS_DENIED`，随后误报 `Missing first \ in exe path!`。`run_checks.ps1` 因此：

1. 直接调用工具链中的 `lib/ivl/ivl.exe` 和绝对路径配置生成 `a.out`；
2. 复制 `vvp.exe` 与 `libvvp-1.dll` 到 `fp16_adjacent/sim/runtime`；
3. 仅补丁该副本中的一个 `GetShortPathNameA` 调用，改为复制已取得的长路径；
4. 用 `-M <tool>/lib/ivl -m system` 加载 `system.vpi`。

该 workaround 只影响 `sim/runtime` 下的测试运行时副本，RTL 和工具链均不依赖此补丁。
