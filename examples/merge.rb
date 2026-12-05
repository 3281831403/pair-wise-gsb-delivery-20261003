#!/usr/bin/env ruby

# Example of explicitly merging several rounds that share one label.
# Values are fixed on purpose so the totals can be checked by hand:
#   round 1: 100 iterations in 10 us
#   round 2: 100 iterations in 90 us
#   round 3: timing invalid (0 us, 0 iterations)
# The merged rate is 200 iterations / 100 us = 2,000,000 i/s.

require "benchmark/ips"
require "json"
require "tmpdir"

def round(label, microseconds, iterations, round_id)
  samples = [
    Benchmark::Timing::MICROSECONDS_PER_SECOND *
      (iterations.to_f / microseconds)
  ]
  stats = Benchmark::IPS::Stats::SD.new(samples, microseconds, iterations)
  entry = Benchmark::IPS::Report::Entry.new(
    label, microseconds, iterations, stats, iterations
  )
  entry.round_id = round_id
  entry
end

report = Benchmark::IPS::Report.new
report.retain_entry(round("same operation", 10, 100, "round-1"))
report.retain_entry(round("same operation", 90, 100, "round-2"))

invalid = Benchmark::IPS::Report::Entry.new("same operation", 0, 0, nil, 0)
invalid.round_id = "round-3"
report.retain_entry(invalid)

merged = report.merge_entries
puts merged.merge_summary
puts
puts merged.entries.first.body

# Export and re-import: the totals stay checkable after the round trip.
Dir.mktmpdir do |dir|
  path = File.join(dir, "merged.json")
  merged.generate_json(path)

  restored = Benchmark::IPS::Report.from_json(File.read(path))
  entry = restored.entries.first

  puts
  puts "after export/import: #{entry.iterations} iterations in " \
       "#{entry.microseconds} us = #{entry.ips} i/s"
end
