# UART Break TX 验证报告

## 结论

- MyHDL 协议检查：通过
- 生成 Verilog/Icarus 协议检查：通过
- MyHDL 与 Verilog 关键时间线对照：完全一致
- Yosys 综合意外锁存器：未发现
- 触发器单元数：133；锁存器单元数：0
- 字节存储：`shift_byte` + 单个 `hold_byte`，共 2 个 8 位寄存器；无 FIFO/字节数组。

## 吞吐时序对照

- 新模块无特殊请求时前两帧起始间隔：200 个时间单位（期望 200）。
- 原 `example/uart_tx/uart_tx.py` 时钟周期：20 个时间单位，每个 UART 比特占一个时钟周期。
- 原示例四个帧的 `DATA` 状态/起始边界：[330, 670, 1010, 1350]
- 时序模型：one clock cycle per UART bit; ten cycles per 8N1 frame；对照结果：一致。

## 场景事件

| 事件 | 时间（共享时间单位） |
| --- | ---: |
| UART 帧 1: `0xB5` 起始 | 230 |
| UART 帧 2: `0x4A` 起始 | 430 |
| UART 帧 3: `0x5A` 起始 | 790 |
| UART 帧 4: `0xC3` 起始 | 1350 |
| UART 帧 5: `0x9C` 起始 | 1550 |
| Break 低电平 | 1010 → 1330，长度 320 |
| Break 请求实际接受脉冲 | 890 → 910 |
| 第二次 Break 请求拒绝脉冲 | 1130 → 1150 |
| Break 结束/恢复脉冲 | 1330 → 1350 |
| `break_accept_cycle` | 38 |
| `reject_count` 终值 | 1 |

## 交付文件

- RTL/MyHDL：`example/uart_break/uart_break_tx.py`
- MyHDL 场景：`example/uart_break/run_myhdl.py`
- Verilog testbench：`example/uart_break/tb_uart_break_demo.v`
- 生成 Verilog：`example/uart_break/build/uart_break_tx.v`
- MyHDL VCD：`example/uart_break/build/myhdl_uart_break.vcd`
- Verilog VCD：`example/uart_break/build/verilog_uart_break.vcd`
- 波形对照 SVG：`example/uart_break/build/waveform_comparison.svg`
- 综合网表/日志：`example/uart_break/build/uart_break_synth.v`、`example/uart_break/build/synthesis.log`

## 复现命令

```powershell
.\.venv\Scripts\python.exe example\uart_break\run_demo.py
```
