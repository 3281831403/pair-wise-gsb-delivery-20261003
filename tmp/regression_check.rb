# frozen_string_literal: true
$LOAD_PATH.unshift File.expand_path('../lib', __dir__)
require 'parallel'

$failures = []
def check(name, condition)
  puts condition ? "PASS: #{name}" : "FAIL: #{name}"
  $failures << name unless condition
end

# ordinary array map across threads and direct
check 'array map in threads', Parallel.map([1, 2, 3], in_threads: 3) { |x| x * 2 } == [2, 4, 6]
check 'array map direct', Parallel.map([1, 2, 3], in_threads: 0) { |x| x * 2 } == [2, 4, 6]

# producer returning Stop, the legacy behavior
src = [10, 20, 30]
src_mutex = Mutex.new
thread_producer = -> { src_mutex.synchronize { src.shift || Parallel::Stop } }
check 'lambda producer with Stop in threads',
      Parallel.map(thread_producer, in_threads: 2) { |(x, _i)| x + 1 } == [11, 21, 31]
direct_src = [10, 20, 30]
check 'lambda producer with Stop direct',
      Parallel.map(-> { direct_src.shift || Parallel::Stop }, in_threads: 0) { |(x, _i)| x + 1 } == [11, 21, 31]

# Queue producer
queue = Queue.new
[1, 2, 3, Parallel::Stop].each { |v| queue.push(v) }
check 'queue producer still works',
      Parallel.map(queue, in_threads: 2) { |(item, _idx)| item } == [1, 2, 3]

# Stop identity comparison still honored (item that is == everything)
item = Object.new
def item.==(_other)
  true
end
values = [item, Parallel::Stop]
check 'producer stop compared by identity',
      Parallel.map(-> { values.shift }, in_threads: 0) { |value| value } == [item]

# each / map_with_index / finish hooks still work
collected = []
Parallel.each([1, 2, 3], in_threads: 0, finish: ->(i, _idx, _r) { collected << i }) {}
check 'each with finish hook', collected.sort == [1, 2, 3]

check 'map_with_index', Parallel.map_with_index([:a, :b], in_threads: 0) { |x, i| [x, i] } == [[:a, 0], [:b, 1]]

# cursor with a Queue source works
q2 = Queue.new
Thread.new do
  [7, 8, Parallel::Stop].each { |v| q2.push(v) }
end
cursor = Parallel.map_with_cursor(q2, Parallel::Cursor.new, in_threads: 2) { |(item, _idx)| item * 10 }
check 'cursor over a Queue completes', cursor.complete? && cursor.results.values.sort == [70, 80]

# cursor results/queryable sequence numbers across two runs
first = [1, 2]
c = Parallel::Cursor.new
Parallel.map_with_cursor(-> { first.shift || Parallel::Wait }, c, in_threads: 0, with_index: true) { |_item, idx| "v#{idx}" }
check 'waiting run leaves queryable confirmed indexes', c.waiting? && c.results[0] == 'v0' && c.results[1] == 'v1'
# resume replays the full source; the two already-confirmed positions are
# consumed and skipped, only the appended third position becomes new work
second = [1, 2, 3]
Parallel.map_with_cursor(-> { second.shift || Parallel::Stop }, c, in_threads: 0, with_index: true) { |_item, idx| "v#{idx}" }
check 'resume adds only the new position while keeping prior results',
      c.results.keys.sort == [0, 1, 2] && c.results[0] == 'v0' && c.results[2] == 'v2' && c.complete?

puts
if $failures.empty?
  puts 'REGRESSION ALL PASSED'
  exit 0
else
  puts "#{$failures.size} FAILED: #{$failures.join(', ')}"
  exit 1
end
