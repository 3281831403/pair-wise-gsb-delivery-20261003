# Sensor Tier Classifier

A MyHDL sensor threshold classifier with per-sample configuration snapshots
and a fixed three-cycle pipeline.

## Behavior

For unsigned `sample`, `lower_threshold`, and `upper_threshold`:

- `sample < lower_threshold` selects `TIER_LOW` (`0`).
- `lower_threshold <= sample < upper_threshold` selects `TIER_MIDDLE` (`1`).
- `sample >= upper_threshold` selects `TIER_HIGH` (`2`).
- `lower_threshold == upper_threshold` makes the middle band empty; the equal
  boundary value is uniquely `TIER_HIGH`.
- `lower_threshold > upper_threshold` is a configuration error. The completed
  result is `tier = TIER_INVALID` (`3`), `valid = 0`, and `error = 1`.

Each accepted `sample_valid` pulse captures the sample and the complete
threshold pair in the first pipeline stage. Later threshold changes, including
a temporary reversed pair caused by updating one boundary first, cannot alter
the tier or ordering association of an already accepted item.

`result_valid` is a one-cycle completion strobe. `tier`, `valid`, and `error`
are held registers for the latest completed result, so they remain stable while
the output waits. Before the first accepted sample, `result_valid`, `valid`,
and `error` are all low; this is distinct from a completed invalid
configuration, which has `result_valid = 1` and `error = 1`.

The pipeline accepts one sample per cycle and has a fixed three-cycle
input-to-output record offset for every sequence of legal or interleaved
configurations.

## Ports

| Port | Direction | Width | Meaning |
| --- | --- | --- | --- |
| `clk` | input | 1 | Rising-edge clock |
| `reset` | input | 1 | Synchronous active-high reset |
| `sample` | input | `width` | Unsigned measurement |
| `sample_valid` | input | 1 | Accept one sample and current thresholds |
| `lower_threshold` | input | `width` | Inclusive lower boundary |
| `upper_threshold` | input | `width` | Exclusive upper boundary |
| `tier` | output | 2 | Held tier code, including `TIER_INVALID` |
| `valid` | output | 1 | Held tier configuration validity |
| `error` | output | 1 | Held reversed-configuration error |
| `result_valid` | output | 1 | One-cycle result completion strobe |

`width` defaults to the width of `sample`; pass `width=8` or `width=16`
explicitly for generated configurations.

## Verification

Run the directed, boundary, random-snapshot, retention, and recovery tests:

```powershell
.venv\Scripts\python.exe -m pytest example/cookbook/sensor_tier/test_sensor_tier.py -q
```

The module was converted with MyHDL for 8- and 16-bit widths and checked with
Yosys `proc; opt; check; stat`. Both widths report zero check problems, contain
no latch cells, and use the same fixed comparator/register structure; only
the bus and comparator widths scale with `width`.
