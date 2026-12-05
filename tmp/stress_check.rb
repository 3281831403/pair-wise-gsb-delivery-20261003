# frozen_string_literal: true
$LOAD_PATH.unshift File.expand_path('../lib', __dir__)
require 'parallel'

# Stress: many items, multiple threads, a gap, and repeated resume cycles.
failures = []
10.times do |iteration|
  total = 50
  source = (0...total).map { |i| "item-#{i}" }

  # build a cursor where a few positions are left pending
  cursor = Parallel::Cursor.new
  source.each_with_index do |item, index|
    cursor.dispatch(index, item)
    next if [3, 17, 40].include?(index) # pretend these never confirmed

    cursor.confirm(index, item, "result-#{index}")
  end
  cursor.requeue_in_flight
  cursor.stop(Parallel::StopReason::WAITING)

  replay = source.dup
  mutex = Mutex.new
  producer = -> { mutex.synchronize { replay.shift || Parallel::Stop } }

  worked = []
  Parallel.map_with_cursor(producer, cursor, in_threads: 8, with_index: true) do |_item, index|
    worked << index
    sleep(rand * 0.002)
    "result-#{index}"
  end

  failures << "iter#{iteration} reworked unexpected indexes" unless worked.sort == [3, 17, 40]
  failures << "iter#{iteration} not complete" unless cursor.complete?
  failures << "iter#{iteration} committed #{cursor.committed_index} != #{total}" unless cursor.committed_index == total
  failures << "iter#{iteration} result count #{cursor.results.size}" unless cursor.results.size == total
end

if failures.empty?
  puts 'STRESS ALL PASSED'
else
  puts failures
  exit 1
end
