#!/usr/bin/env ruby

# Precision-based early stopping.
#
# Instead of measuring for a fixed wall-clock duration, the job measures one
# window at a time and stops as soon as the most recent valid window
# observations fluctuate below a relative precision target.
#
# Run: ruby examples/precision.rb
require 'benchmark/ips'

Benchmark.ips do |x|
  # precision: stop once the coefficient of variation of the last
  #   `min_windows` valid window rates is <= 5%.
  # window:    each measurement window is 0.25 seconds.
  # min_windows: always settle at least 3 valid windows before stopping.
  # max_windows: give up after 10 window attempts (the budget). The fixed
  #   `time`/`window` ratio is used as the budget when this is omitted.
  x.config(
    warmup: 1,
    precision: 0.05,
    window: 0.25,
    min_windows: 3,
    max_windows: 10,
  )

  x.report("stable") { 1 + 2 }
  x.compare!
end
