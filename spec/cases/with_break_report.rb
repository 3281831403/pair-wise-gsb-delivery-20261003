# frozen_string_literal: true
require './spec/cases/helper'
$stdout.sync = true # otherwise results can go weird...

method = ENV.fetch('METHOD')
in_worker_type = :"in_#{ENV.fetch('WORKER_TYPE')}"
worker_size = (ENV['WORKER_SIZE'] || 2).to_i
on_break = ENV.fetch('ON_BREAK').to_sym
SECOND_BREAK = ENV['SECOND_BREAK'] == 'true'

ARGV.freeze # make ractor happy

# item 0 raises the first break while item 1 is still in-flight,
# everything else was never handed to a worker
class Callback
  def self.call(x)
    $stdout.sync = true
    if x == 0
      sleep 0.1 # let the other worker pick up item 1 first
      raise Parallel::Break, :first
    end
    sleep 0.5 # still running when the break arrives
    raise Parallel::Break, :second if SECOND_BREAK
    x
  end
end

options = { in_worker_type => worker_size, on_break: on_break }
report =
  if in_worker_type == :in_ractors
    Parallel.public_send(method, (0...10).to_a, options.merge(ractor: [Callback, :call]))
  else
    Parallel.public_send(method, (0...10).to_a, options) { |x| Callback.call x }
  end

print [
  "value=#{report.value.inspect}",
  "results=#{report.results.inspect}",
  "statuses=#{(0...10).map { |i| report.status(i) }.join(',')}",
  "next=#{report.next_index}",
  "pending=#{report.pending_indexes.inspect}",
  "cancelled=#{report.cancelled_indexes.inspect}",
  "breaks=#{report.breaks.map(&:value).inspect}"
].join(' ')
