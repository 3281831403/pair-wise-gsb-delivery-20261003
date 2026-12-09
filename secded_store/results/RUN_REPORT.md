# SECDED Store Validation Report

Generated: 2026-12-09T08:10:47.425822+00:00

Overall passed: **True**

## Checks

- single_codeword_storage_audit: **PASS**
  - codeword arrays: ['storage_mem']; data-width arrays: none
- codec_exhaustive: **PASS**
  - `CODEC PASS checks=23552 data_width=8 code_width=13`
  - log: `results\codec.log`
  - metrics: 
- system_depth1: **PASS**
  - `SYSTEM PASS depth=1 checks=517`
  - log: `results\system_depth1.log`
  - metrics: checks=517, wq_depth_parameter=1, wq_max_count_observed=1, regular_access_latency_min_cycles=1, regular_access_latency_max_cycles=1, regular_access_latency_average_cycles=1, perf_corrected=7, perf_uncorrectable=1, perf_collisions=2, perf_wb_applied=3, perf_wb_skipped=2, perf_wb_merged=2, perf_rd_stalls=3
  - VCD: `waveforms\system_depth1.vcd` (92743 bytes); missing signals: none
  - timeline: `results\waveform_timeline_depth1.txt` (59 rows)
- system_depth2: **PASS**
  - `SYSTEM PASS depth=2 checks=635`
  - log: `results\system_depth2.log`
  - metrics: checks=635, wq_depth_parameter=2, wq_max_count_observed=2, regular_access_latency_min_cycles=1, regular_access_latency_max_cycles=1, regular_access_latency_average_cycles=1, perf_corrected=10, perf_uncorrectable=1, perf_collisions=2, perf_wb_applied=4, perf_wb_skipped=4, perf_wb_merged=2, perf_rd_stalls=3
  - VCD: `waveforms\system_depth2.vcd` (111040 bytes); missing signals: none
  - timeline: `results\waveform_timeline_depth2.txt` (74 rows)
- system_depth4: **PASS**
  - `SYSTEM PASS depth=4 checks=685`
  - log: `results\system_depth4.log`
  - metrics: checks=685, wq_depth_parameter=4, wq_max_count_observed=4, regular_access_latency_min_cycles=1, regular_access_latency_max_cycles=1, regular_access_latency_average_cycles=1, perf_corrected=12, perf_uncorrectable=1, perf_collisions=2, perf_wb_applied=6, perf_wb_skipped=4, perf_wb_merged=2, perf_rd_stalls=3
  - VCD: `waveforms\system_depth4.vcd` (116500 bytes); missing signals: none
  - timeline: `results\waveform_timeline_depth4.txt` (82 rows)
- yosys_synthesis: **PASS**
  - log: `results\synthesis_yosys.log`
  - Yosys check reports: 3; latch messages: none
- verilator_lint: **PASS**
  - log: `results\verilator_lint.log`

## Requirement Mapping

- Single-bit reads return corrected data and queue one repair; after the APPLIED event a normal read returns clean data.
- Double-bit reads return status 2 and never enter the queue.
- Queue-head full writes report SKIPPED; partial writes report MERGED and commit the exact merged word.
- Partial A5/d7 case: raw 25, repair mask 80, write mask 0F, final A0.
- Same-cycle read/write to one address is write-first, status 0, collision 1, repair mask 0, and no queued stale correction.
- A conflict on one address does not stop an APPLIED event for another queued address.
- Depths 1, 2 and 4 measure high-water count, fill to full, backpressure a fresh correction, then drain in FIFO order.
- Normal read and write latency is one clock in every run.
- Storage is one codeword array per location; no data-width shadow memory is declared.

## Evidence

- `results/summary.json`
- `results/RUN_REPORT.md`
- `waveforms/system_depth1.vcd`, `system_depth2.vcd`, `system_depth4.vcd`
- `results/waveform_timeline_depth*.txt`
- `results/synthesis_yosys.log`, `results/verilator_lint.log`
