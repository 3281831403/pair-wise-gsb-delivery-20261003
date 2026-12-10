# Diagnostic Selector

`rtl/diagnostic_selector.v` is a parameterized one-hot diagnostic selector.
The default width is four channels; set `WIDTH` to any supported wider value.

## Classification

The raw bitmap is classified combinationally:

- `input_empty_o`: `onehot_i == 0`
- `input_legal_o`: exactly one input bit is set
- `input_multi_o`: two or more input bits are set
- `input_status_o`: `0` for empty, `1` for legal, `2` for multi-select
- `direct_index_o`: binary index of the unique set bit; it is meaningful only
  when `input_legal_o` is high. Legal channel zero therefore gives
  `direct_index_o == 0` together with `input_legal_o == 1`, which is distinct
  from `input_empty_o == 1`.

The multi-select detector uses `onehot_i & (onehot_i - 1'b1)` and a reduction
OR, so it does not enumerate all illegal bit patterns.

## Held Result And Handshake

A legal sample is accepted when:

```text
accept_w = input_legal_o && (!result_valid_o || result_ready_i)
```

The accepted one-hot value is stored in a clocked register and presented on
`result_onehot_o`, `result_index_o`, and `result_valid_o`. While
`result_valid_o` is high and `result_ready_i` is low, the result remains
stable. Later empty or multi-select cycles update only the fault bookkeeping
and cannot overwrite the held selection.

There is no required empty cycle or cooldown after an invalid pattern. A legal
sample on the next cycle is accepted immediately when the result slot is free
or the consumer is simultaneously taking the previous result.

`accepted_count_o` increments once for every accepted legal beat. Two adjacent
cycles with the same channel are therefore counted as two samples and are not
merged.

## Backend Output

`backend_fire_o` is a registered one-cycle acceptance indicator. When it is
high, `backend_channel_o` is the accepted legal one-hot channel and
`backend_index_o` is its index. Only legal samples can set `backend_fire_o`;
empty and multi-select patterns never drive a backend channel.

A backend that prefers a stable select level can use
`result_onehot_o` together with `result_valid_o`; a backend that prefers a
strobe can use `backend_fire_o` together with `backend_channel_o`.

## Fault Bookkeeping

The fault sideband is independent of the held selection:

- `fault_event_o`: registered invalid-sample event
- `fault_sticky_o`: set after any invalid sample
- `fault_kind_o`: `0` none, `1` empty, `2` multi-select
- `fault_count_o`: saturating count of invalid sampled cycles
- `fault_clear_i`: synchronous clear of sticky fault state and count

## Resource Bound

The design contains only `O(W)` state bits for the selected channel and fixed
width status/counter registers. Classification and index encoding use
linear/additive tree-style logic rather than a `2**W` lookup table or separate
storage for illegal combinations. All state is implemented with clocked
flip-flops; Yosys reports no latch cells and `check` reports zero problems for
`WIDTH = 4`, `8`, and `16`.

## Verification

The self-checking testbench is `tb/tb_diagnostic_selector.v`. It covers:

- Every bitmap for widths 4, 8, and 16
- All legal channel indices, including legal channel zero
- Empty and multi-select classification, including a multi pattern containing
  bit zero
- Immediate recovery after invalid patterns without an empty cycle
- Consumer stall followed by empty and multi-select faults
- Fault accumulation and clear without disturbing the held result
- Two sequential consumer confirmation cycles with invalid inputs
- Two adjacent legal samples on the same channel
- A 200-cycle randomized stimulus sequence with protocol monitors

Run the automated checks with:

```powershell
python -m pytest tests/test_diagnostic_selector.py -q
```

The pytest module runs Icarus Verilog for `WIDTH=4,8,16` and Yosys structural
checks for the same widths. A direct four-channel simulation can also be run
with:

```powershell
iverilog -g2012 -Wall -o build/tb4.vvp tb/tb_diagnostic_selector.v rtl/diagnostic_selector.v
vvp build/tb4.vvp
```

For width eight, add `-DWIDTH_OVERRIDE=8` to the Icarus command.
