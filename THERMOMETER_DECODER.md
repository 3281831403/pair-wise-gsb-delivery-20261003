# 多档比较位证据解码器

本目录新增了一个可综合的 MyHDL 温度计码（thermometer code）等级解码器，用于处理比较器排中常见的单缺口、孤立高位和证据不足形状。

## 文件

- `thermometer_level_decoder.py`：Python 参考分类器、MyHDL 组合分类器、三拍 valid/ready 流水线和 Verilog 转换入口。
- `thermometer_decoder.py`：直观的兼容入口，提供 `decode(bits, width)` 和 `ThermometerDecoder` 别名。
- `test_thermometer_level_decoder.py`：全枚举、故障构造、MyHDL RTL 等价、流水线时序、反压和 Yosys 资源比测试。
- `build/thermometer/thermometer_level_decoder_w8.v`、`build/thermometer/thermometer_level_decoder_w16.v`：由 MyHDL 生成的 Verilog（运行转换命令后刷新）。

## 编码约定

默认 `bits[0]` 对应最低阈值，`bits[width-1]` 对应最高阈值。合法等级 `L` 的连续亮位为：

```text
L = 0              -> 000...000
1 <= L < width     -> bits[L-1:0] = 1，其余为 0
L = width          -> 全 1
```

例如 8 位向量 `8'h1F` 是合法等级 5，`8'h07` 是合法等级 3。Python 模型也支持 `bit_order="msb_first"`，会先反转位序再按上述规则分类；RTL 顶层固定使用 LSB-first 约定。

## 状态与诊断

`status`：

| 值 | 名称 | 含义 |
|---:|---|---|
| 0 | `OK` | 输入本身是合法全零、全满或连续亮位 |
| 1 | `CORRECTED` | 只有一种有充分形状证据的单故障修正 |
| 2 | `UNCERTAIN` | 存在相邻双缺失、双解释或复杂形状 |

`diagnostic`：

| 值 | 常量 | 形状 |
|---:|---|---|
| 0 | `LEGAL_ZERO` | 全零 |
| 1 | `LEGAL_FULL` | 全满 |
| 2 | `LEGAL_THERMOMETER` | 普通连续亮段 |
| 3 | `GAP_CORRECTED` | 单个内部/边缘缺口，填补后得到合法等级 |
| 4 | `ISOLATED_HIGH_CORRECTED` | 边界连续段之外只有一个远距孤立高位 |
| 5 | `UNCERTAIN_ADJACENT_GAP` | 严格的相邻双洞签名，如 `1001` 或开头 `001...` |
| 6 | `UNCERTAIN_DUAL_INTERPRETATION` | `1^g 0 1` 同时可解释为单缺口或孤立高位 |
| 7 | `UNCERTAIN_COMPLEX` | 多段、交替或其他无法唯一归因的形状 |

其他输出：

- `level`：策略主结果。合法时为确切等级；可信修正时为修正等级；不确定时保留直接数亮位读数 `raw_level`。
- `raw_level`：直接统计亮位数，也就是题述“直接数亮位”的原始单路读数；合法输入下它与 `level` 完全相同。
- `top_level`：最高亮位下标加一；无亮位时为 0。
- `fault_position`：缺口或孤立高位位置；无单一故障位置时为 `width`。
- `candidate_a`、`candidate_b`：不确定形状的两个候选等级；无候选时为 `width+1`。
- `corrected`、`uncertain`、`legal`：独立状态标志。

## 关键对照

两个 8 位输入都有 4 个亮位，但形状和诊断不同：

```text
8'h1B = 0001_1011：bits 0,1,3,4 亮，bit 2 掉位
  raw_level = 4，level = 5，diagnostic = GAP_CORRECTED(3)

8'h87 = 1000_0111：bits 0,1,2 和 bit 7 亮
  raw_level = 4，level = 3，diagnostic = ISOLATED_HIGH_CORRECTED(4)
```

因此诊断不依赖亮位总数，而依赖连续段、缺口长度、高位段长度和边界附着关系。

以下形状进入明确不确定状态：

```text
8'hE7 = 1110_0111：内部相邻两位缺失
8'h19 = 0001_1001：边界附近相邻两位缺失
8'h04 = 0000_0100：开头双零后只有一个亮段，存在边缘解释
8'hBF = 1011_1111：可解释为等级 6 加孤立高位，或全满缺少 bit 6
8'h02 = 0000_0010：可解释为全零加高位，或等级 2 缺少最低位
```

位于增长端边缘的单掉位若直接变成某个合法短温度计码，则按合法输入读回，不虚构不可观测的修正；这保证已知合法的原单路等级读回保持原样。

## 流水线与握手

顶层 `ThermometerLevelDecoder` 是三级流水线：

1. 输入寄存器采样 `bits/in_valid`；
2. 组合形状分类；
3. 中间结果寄存器与最终输出寄存器。

无反压时，首个结果在第三个上升沿后出现，之后每拍输出一个结果。`in_ready` 由输出握手生成：当 `out_valid=1` 且 `out_ready=0` 时，流水线保持所有级，`in_ready=0`，已等待的读数不会被新输入挤掉。下游恢复 `out_ready=1` 后，流水线继续按每拍一个结果推进。

复位为高有效同步复位 `reset`。所有输出都在时钟块或组合块中完整赋值，Yosys `check` 未报告锁存或明显问题。

## 生成与验证

生成 8/16 位 Verilog：

```powershell
.\.venv\Scripts\python.exe thermometer_level_decoder.py
```

运行完整测试：

```powershell
.\.venv\Scripts\python.exe -m pytest test_thermometer_level_decoder.py -q
```

测试覆盖：

- 8 至 16 位全部合法码；
- 8 位全部 256 种形状和 16 位全部 65536 种形状的策略不变量与诊断计数；
- 所有单缺口、单孤立高位和相邻双缺失构造；
- MyHDL 组合 RTL 对 8 位全枚举与 Python 参考模型逐字段一致；
- 三级延迟、连续吞吐和输出反压保持；
- Yosys 对 W8/W16 的 `synth -flatten -noabc; stat; check`，并断言 `cells(W16) / cells(W8) <= 3`。

最近一次完整测试结果为 `33 passed`。Yosys 通用单元统计为 W8 `1756` 个单元、W16 `4200` 个单元，比值约 `2.39`，满足 16 位单元用量不超过 8 位三倍的约束；两次 `check` 均报告 0 problems。
