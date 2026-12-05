#!/usr/bin/env ruby

# Multi-platform / multi-writer checkpointing with a measurement plan.
#
# Several independent invocations (for example one per platform, Ruby version,
# or parameter set) write into the same hold file. Each contribution is keyed by
# its measurement id rather than its label, so two measurements that share a
# label but use different parameters never overwrite each other.
#
# The plan only completes once every expected contribution is present. Re-running
# an already committed contribution (for example after a power loss) is a no-op.
#
#   PLAN=plan-a MEASUREMENT=A ruby examples/plan_hold.rb
#   PLAN=plan-a MEASUREMENT=B ruby examples/plan_hold.rb
#   # plan-a is now complete and the file is kept for other plans:
#   PLAN=plan-b MEASUREMENT=A ruby examples/plan_hold.rb
#
# The same label ("same-name") is reused below; the explicit :id keeps the two
# plans' "A" measurements distinct in the shared file.

require 'benchmark/ips'

plan = ENV.fetch('PLAN', 'plan-a')
measurement = ENV.fetch('MEASUREMENT', 'A')
hold_file = ENV.fetch('HOLD_FILE', 'plan_hold.json')

Benchmark.ips do |x|
  x.config(warmup: 0.001, time: 0.001, quiet: true)

  x.report('same-name', id: measurement) do
    'Bruce'.inspect
  end

  # The plan waits for both A and B. Pass `expects:` to override the ids when
  # they differ from the items registered in a single invocation.
  x.hold!(hold_file, plan: plan, expects: %w[A B])
end
