# SECDED 小存储与纠错回写队列

本目录是一个模块级、可综合的 Verilog/SystemVerilog 交付：8 位数据、13 位
SECDED 码字（8 data + 4 Hamming + 1 overall parity），带有界纠错回写队列、
显式状态/来源标志、自检查测试平台、VCD 波形、事务时间线和一键校验脚本。

核心行为：

- 单比特错误首次读口即返回纠正后数据，并把一条纠错记录放入回写队列；回写
  完成后，后续普通读返回干净数据和 `status=OK`。
- 双比特错误返回 `status=UNCORRECTABLE`，不进入回写队列。
- 主机写永远占用主存储写端口，旧纠错记录不能覆盖新写入；同地址冲突按
  `SKIPPED`（全宽覆盖）或 `MERGED`（部分覆盖）报告。
- 同周期同地址读/写为 write-first：读口返回本次真正提交的写数据，`status=OK`、
  `collision=1`，不残留旧 syndrome/repair-mask 标志。
- 主存储每地址只有一个 13 位码字数组，没有等宽数据影子 RAM。

## 目录

- `rtl/secded_defs.vh`：SECDED 几何位置函数。
- `rtl/secded_encoder.v`：系统化扩展 Hamming 编码器。
- `rtl/secded_decoder.v`：译码、纠正、原始载荷、纠正掩码和错误位置。
- `rtl/secded_writeback_queue.v`：深度可配的有界 FIFO、同地址合并/跳过、
  高水位计数和终态事件。
- `rtl/secded_store.v`：顶层存储、读写口、冲突仲裁、部分写合并、性能计数器
  和波形调试端口。
- `tb/tb_secded_codec.sv`：256 个数据模式下的无错、全部单比特、全部双比特
  穷尽检查（23552 次场景）。
- `tb/tb_secded_store.sv`：单/双/无错三组、队头全写/部分写冲突、非队头顺序
  更新、同周期读写、跨地址隔离、深度 1/2/4 满载与回写。
- `scripts/run_validation.py`：编译、仿真、指标解析、VCD 信号检查、事务
  时间线、Yosys 综合和 Verilator lint。
- `scripts/vcd_timeline.py`：从 VCD 提取 `READ/EVENT/MEMWR` 事务表。
- `scripts/synth_check.ys`：Yosys 综合检查脚本。
- `waveforms/`、`results/`：实际运行产生的 VCD、日志、指标和报告。

## 接口状态

读响应 `rd_rsp_status_o`：

| 值 | 含义 | 伴随信息 |
|---:|---|---|
| `2'd0` | 无错正常数据；同周期同地址读写返回新值时也为 OK | `rd_rsp_collision_o=0/1` |
| `2'd1` | 检测并纠正单比特错误 | `rd_rsp_data_o` 为纠正后数据；`rd_rsp_raw_data_o` 为原始载荷；`rd_rsp_repair_mask_o` 是数据域实际翻转掩码；`rd_rsp_error_pos_o` 是码字零基位置 |
| `2'd2` | 双比特不可纠正 | 返回原始译码载荷，不进入回写队列 |

写响应 `wr_rsp_action_o`：

| 值 | 含义 |
|---:|---|
| `2'd0` | 直接写（没有同地址待回写记录） |
| `2'd1` | 全宽写取代同地址待回写记录，产生 `SKIPPED` 事件 |
| `2'd2` | 部分写；掩码内取新数据，掩码外取纠正/已提交基值，产生 `MERGED` 事件 |

`wr_rsp_base_status_o` 说明部分写使用的基值来源：`0` 干净、`1` 已纠正、
`2` 不可纠正。最后一种不会静默当成干净数据使用。

回写事件 `wb_evt_kind_o`：

| 值 | 事件 | 含义 |
|---:|---|---|
| `2'd0` | `WB_APPLIED` | 队头待修复字已写入主存储 |
| `2'd1` | `WB_SKIPPED` | 同地址全宽新写已提交，旧纠正记录作废 |
| `2'd2` | `WB_MERGED` | 同地址部分写已提交合并字，旧纠正只贡献未被掩码覆盖的位 |

`wb_evt_write_mask_o` 记录最近一次使该记录退役的主机写掩码；`APPLIED` 事件
该字段为 0，因此波形上能直接区分“后台修复”和“被主机写取代/合并”。

队列状态输出包括 `wq_count_o`、累计高水位 `wq_high_water_o`、`wq_full_o`、
`wq_empty_o`、队头地址/数据/状态。顶层还输出 `cycle_count_o` 和读、写、
纠正、DED、冲突、队列修复、applied/skipped/merged 计数。

## 顺序与冲突规则

1. 普通读在请求被采样后的下一个时钟周期返回。译码是组合的，响应寄存器在
   同一周期，因此常规读延迟固定为 1 个时钟。
2. 可纠正读若地址没有已排队记录，会把纠正后数据放入队列；同地址重复读
   通过队列查表抑制重复入队。
3. 队列按 FIFO 顺序回写。无主机写时，队头 `PENDING` 记录产生 `WB_APPLIED`
   并写回 ECC 码字。
4. 主机写始终占用主存储写端口。若写地址等于当前队头，该写在同一时钟沿
   优先写入；队列弹出该记录并产生 `SKIPPED` 或 `MERGED` 事件，不会再用旧
   纠正字写内存。
5. 若写命中尚在队列后部的同地址记录，该记录按最新主机提交更新为
   `SKIPPED/MERGED`，并保存实际提交的合并字。它到达队头时只报告处置事件，
   不再发起旧回写。先部分写、后全写时，最终事件为 `SKIPPED`，符合最新一次
   已确认写入的语义。
6. 同周期独立读、写不同地址可并行；同周期读、写同地址定义为 write-first：
   读口返回本次组装后的写数据，`status=OK`、`collision=1`，
   `repair_mask/syndrome=0`，因此不会把旧错误字送入纠正队列。
7. 队列满且新的单比特修复无法去重时，`rd_req_ready_o=0` 产生反压；干净读、
   DED 读和已命中队列地址的读不受影响。

## 部分写位级证据

深度 1 波形和日志中的主部分写场景使用：

- 原干净数据：`8'hA5`。
- 在数据位 `d7` 对应的码字位置 `11` 注入单比特翻转；首次读得到
  `data=A5`、`raw=25`、`status=1`、`repair_mask=80`、`error_pos=11`。
- 待回写记录在队头时，对地址 `1` 执行 `wr_data=8'h00`、`wr_mask=8'h0F`，
  只更新低 4 位。
- 合并结果为 `(A5 & F0) | (00 & 0F) = A0`；事件为
  `kind=MERGED`、`evt_data=A0`、`evt_write_mask=0F`，实际存储码字为 `0A0A`。
- 随后普通读地址 `1` 返回 `A0/status=0/repair_mask=0`。

因此 `repair_mask=80` 证明修复影响 bit 7，`evt_write_mask=0F` 证明新写入
影响 bit 3..0，二者不相交；最终 `A0` 同时保留修复后的高 nibble 和新写入
的低 nibble。

## 覆盖与实测结果

最终本机使用 OSS CAD Suite 工具链运行 `python scripts/run_validation.py`，
全部阶段通过：

| 阶段 | 结果 | 关键实测 |
|---|---|---|
| 单码字存储审计 | PASS | 一个 `reg [CODE_W-1:0] storage_mem [0:MEM_WORD-1]`；无等宽数据数组 |
| Codec 穷尽 | PASS | 256 patterns；`codec_checks=23552`；覆盖全部 13 个单比特位置和 78 个双比特对 |
| System depth=1 | PASS | `checks=517`；`wq_max_count_observed=1`；延迟 min/max/avg=1；`perf_rd_stalls=3` |
| System depth=2 | PASS | `checks=635`；`wq_max_count_observed=2`；延迟 1 |
| System depth=4 | PASS | `checks=685`；`wq_max_count_observed=4`；满载背压、排队顺序和非队头最新提交均通过 |
| Yosys 0.71 综合 | PASS | `synth -top secded_store` + `check`：`Found and reported 0 problems.`；无锁存器推断 |
| Verilator 5.055 lint | PASS | `--lint-only -Wall`，0 warnings / 0 errors |

深度 1 专门构造了“一项纠正占满队列、新修复被反压 3 个周期、释放后正常
回写”的路径。深度 2/4 构造了多地址排队、`wq_full=1`、高水位等于配置深度、
再按 FIFO 顺序排水的路径。所有常规读/写事务在 TB 中测得的延迟均为 1 个
时钟。

其他定向场景：

- 地址 `C` 未先读、直接部分写到带潜伏单错的字，`wr_rsp_base_status=1`，
  合并结果 `9A` 同时修复 `d7` 并写入低 nibble；
- 地址 `2` 的 check-bit 单错（位置 7，data mask 0）被全宽写 `3C/FF` 取代；
- 地址 `3` 注入位置 `0,11` 双错并报告 DED；
- 地址 `4` 为无错组；
- 地址 `5` 同周期全宽读写 write-first；
- 地址 `6` 同周期部分读写在已有纠正记录上合并为 `BA`；
- 地址 `7/9` 证明地址 `7` 的冲突只退役自身，地址 `9` 的纠正仍独立
  `APPLIED`；
- 地址 `E/F` 证明非队头记录先部分写、后全写时，最终按 `SKIPPED/33` 报告，
  不会被旧部分合并值或旧纠正值覆盖。

## 复跑方式

Windows PowerShell：

```powershell
cd secded_store
python scripts\run_validation.py
# 或
.\scripts\run_checks.ps1
```

脚本会查找 PATH 中的 `iverilog`、`vvp`、`yosys` 和 `verilator_bin`，也会
使用本机 OSS CAD Suite 候选路径。运行后查看：

- `results/RUN_REPORT.md`：人类可读覆盖报告。
- `results/summary.json`：所有步骤、指标、VCD 检查和日志路径。
- `results/system_depth1.log` 等：完整事务和断言日志。
- `results/waveform_timeline_depth1.txt` 等：从 VCD 提取的关键事务表。
- `waveforms/system_depth1.vcd` 等：可用 GTKWave 打开的完整波形；重点信号为
  `rd_rsp_*`、`wb_evt_*`、`wq_count_o`、`wq_high_water_o`、
  `wq_head_*`、`dbg_mem_wr_*`。

单独运行某个深度：

```powershell
iverilog -g2012 -DSECDED_WB_DEPTH=1 -Irtl -o build/tb_d1.vvp `
  rtl/secded_encoder.v rtl/secded_decoder.v `
  rtl/secded_writeback_queue.v rtl/secded_store.v `
  tb/tb_secded_store.sv
vvp build/tb_d1.vvp +VCD_FILE=waveforms/system_depth1.vcd
```

## 综合与存储代价

主存储只有一个 `CODE_W=13` 位宽的 `storage_mem[0:15]`（默认 `ADDR_WIDTH=4`），
保存完整 SECDED 码字；没有再实例化一份等宽数据存储或数据影子 RAM。纠错所需
的临时状态只存在于深度参数化的小 FIFO 中，每项包含地址、8 位数据、8 位写
掩码、2 位状态和 valid。

Yosys 通用综合会把小存储映射为触发器/存储器逻辑；面向 FPGA/ASIC 的目标
综合可由对应 memory 库进一步推断 RAM。队列深度通过 `WB_DEPTH` 参数调整。

```verilog
secded_store #(
    .DATA_WIDTH(8),
    .ADDR_WIDTH(4),
    .WB_DEPTH  (1)   // 最大回写队列深度；测试覆盖 1/2/4
) u_store (...);
```
