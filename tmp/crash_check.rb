# frozen_string_literal: true
$LOAD_PATH.unshift File.expand_path('../lib', __dir__)
require 'parallel'

# Simulate a hard stop: items dispatched/in-flight but never confirmed must be
# requeued to pending so a later resume replays exactly that unfinished work.
cursor = Parallel::Cursor.new
cursor.dispatch(0, :a); cursor.confirm(0, :a, 'r0')
cursor.dispatch(1, :b) # in flight when the process dies
cursor.dispatch(2, :c) # in flight when the process dies

# map_with_cursor calls requeue_in_flight at the end; emulate the crash boundary
cursor.requeue_in_flight

raise 'in-flight should be empty' unless cursor.in_flight.empty?
raise 'unfinished work must return to pending' unless cursor.pending == { 1 => :b, 2 => :c }
raise 'committed frontier stays at 1' unless cursor.committed_index == 1

dumped = Marshal.load(Marshal.dump(cursor))
raise 'pending must survive persistence' unless dumped.pending == { 1 => :b, 2 => :c }
raise 'confirmed result must survive persistence' unless dumped.results[0] == 'r0'

# resume: replay full source, only pending indexes get reworked
source = [:a, :b, :c]
mutex = Mutex.new
producer = -> { mutex.synchronize { source.shift || Parallel::Stop } }
worked = []
Parallel.map_with_cursor(producer, dumped, in_threads: 3, with_index: true) do |_item, index|
  worked << index
  "r#{index}"
end

raise "expected [1,2] got #{worked.sort}" unless worked.sort == [1, 2]
raise 'should complete' unless dumped.complete?
raise 'all results present' unless dumped.results.keys.sort == [0, 1, 2]
puts 'CRASH/RESUME CHECK PASSED'
