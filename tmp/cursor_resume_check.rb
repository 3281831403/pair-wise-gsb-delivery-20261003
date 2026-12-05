# frozen_string_literal: true
# Deterministic, in-process replay of the resumable cursor scenario.
# No external jobs: a fake in-memory producer and a synchronous work block.
$LOAD_PATH.unshift File.expand_path('../lib', __dir__)
require 'parallel'

$failures = []
def check(name, condition)
  puts condition ? "PASS: #{name}" : "FAIL: #{name}"
  $failures << name unless condition
end

TEXT = 'same-text'

# Producer that serves a fixed list, optionally pausing (Wait) once after the
# first N items, then finally ending the whole range with Stop.
class FakeProducer
  def initialize(items, wait_after: nil)
    @items = items
    @wait_after = wait_after
    @served = 0
    @waited = false
    @mutex = Mutex.new
  end

  def call
    @mutex.synchronize do
      if @wait_after && !@waited && @served >= @wait_after
        @waited = true
        return Parallel::Wait
      end
      @served += 1
      @items.shift || Parallel::Stop
    end
  end
end

# ---------------------------------------------------------------------------
# 1) A batch that stops mid-way: positions 1,2,3 are read; only 1 and 3 finish,
#    position 2 stays unconfirmed. The run pauses because the producer Waits.
# ---------------------------------------------------------------------------
items = [[1, TEXT], [2, TEXT], [3, TEXT]]
# Pause immediately after the 3 items have been handed out, while #2 is still
# pending. Use 1 worker so dispatch/confirm ordering is fully deterministic and
# item 3 can only confirm after item 2 settles; to leave 2 unconfirmed while 3
# confirms we instead drive the cursor explicitly (see below) which mirrors how
# a crash mid-batch leaves the checkpoint on disk.

# Build the exact checkpoint a hard stop would persist: 1 and 3 confirmed,
# 2 dispatched but not confirmed.
cursor = Parallel::Cursor.new
cursor.dispatch(0, items[0])
cursor.confirm(0, items[0], 'result-1')
cursor.dispatch(1, items[1]) # position 2: taken out, never confirmed
cursor.dispatch(2, items[2])
cursor.confirm(2, items[2], 'result-3')
cursor.requeue_in_flight
cursor.stop(Parallel::StopReason::WAITING)

check 'checkpoint frontier only reaches position 1 (index 0)',
      cursor.committed_index == 1
check 'position 2 (index 1) is the single pending/unconfirmed item',
      cursor.pending.keys == [1]
check 'position 3 (index 2) stays confirmed despite finishing ahead of 2',
      cursor.results[2] == 'result-3'
check 'checkpoint records why production stopped: waiting for new data',
      cursor.waiting? && cursor.stop_reason == Parallel::StopReason::WAITING
check 'previously confirmed sequence numbers stay queryable',
      cursor.results[0] == 'result-1' && cursor.results[2] == 'result-3'

# ---------------------------------------------------------------------------
# 2) Persist and restore the cursor (the "saveable" entry point).
# ---------------------------------------------------------------------------
restored = Marshal.load(Marshal.dump(cursor))
check 'saved cursor keeps the committed frontier', restored.committed_index == 1
check 'saved cursor keeps pending work', restored.pending.keys == [1]
check 'saved cursor keeps the stop reason', restored.waiting?
check 'saved cursor keeps confirmed results', restored.results[2] == 'result-3'

# ---------------------------------------------------------------------------
# 3) Resume from position 2. Position 3 is already done and must not be
#    reworked; a brand-new position 4 carries the identical text and must not
#    overwrite the old committed position that happens to have the same value.
# ---------------------------------------------------------------------------
resume_items = [
  [1, TEXT], # index 0 -> committed, skipped without calling the work block
  [2, TEXT], # index 1 -> pending, redelivered and now completed
  [3, TEXT], # index 2 -> already confirmed, skipped
  [4, TEXT]  # index 3 -> new item, same text as the rest
]
producer = FakeProducer.new(resume_items)
worked_indexes = []
Parallel.map_with_cursor(producer, restored, in_threads: 0, with_index: true) do |item, index|
  worked_indexes << index
  "result-" + (index + 1).to_s
end

check 'resume runs the work block only for pending (index 1) and new (index 3)',
      worked_indexes.sort == [1, 3]
check 'already finished position 3 is not counted a second time',
      !worked_indexes.include?(2)
check 'already committed position 1 is not reworked',
      !worked_indexes.include?(0)
check 'identical payload cannot replace an earlier committed position',
      restored.results[0] == 'result-1' && restored.results[2] == 'result-3'
check 'new position 4 (index 3) is confirmed',
      restored.results[3] == 'result-4'
check 'producer read the true end (Stop) and the whole range is complete',
      restored.complete? && restored.committed_index == 4

# ---------------------------------------------------------------------------
# 4) Multi-threaded resume: pending redelivery never hands one item to two
#    workers and confirmed items are never re-run.
# ---------------------------------------------------------------------------
cursor2 = Marshal.load(Marshal.dump(cursor))
fresh_items = [[1, TEXT], [2, TEXT], [3, TEXT], [4, TEXT]]
producer2 = FakeProducer.new(fresh_items)
worked2 = []
Parallel.map_with_cursor(producer2, cursor2, in_threads: 4, with_index: true) do |item, index|
  worked2 << index
  sleep 0.001
  "result-" + (index + 1).to_s
end
check 'threaded resume works each unconfirmed index exactly once',
      worked2.sort == [1, 3]
check 'threaded resume leaves nothing pending and completes the range',
      cursor2.complete? && cursor2.committed_index == 4

# ---------------------------------------------------------------------------
# 5) Backward compatibility + opt-in Wait semantics.
# ---------------------------------------------------------------------------
check 'legacy producer returning Stop still ends a normal map',
      Parallel.map(-> { Parallel::Stop }, in_threads: 0) { |x| x } == []

wait_items = [Parallel::Wait, Parallel::Stop]
wait_cursor = Parallel::Cursor.new
wait_mutex = Mutex.new
Parallel.map_with_cursor(
  -> { wait_mutex.synchronize { wait_items.shift } },
  wait_cursor,
  in_threads: 0
) { |x| x }
check 'Wait is honored only with a cursor and records a waiting stop',
      wait_cursor.waiting? && wait_cursor.pending.empty?

begin
  Parallel.map(-> { Parallel::Wait }, in_threads: 0) { |x| x }
  check 'Wait without a cursor is not silently swallowed', false
rescue StandardError
  check 'Wait without a cursor is not silently swallowed', true
end

begin
  Parallel.map_with_cursor([1, 2, 3], Parallel::Cursor.new, in_threads: 0) { |x| x }
  check 'cursor rejects an enumerable source', false
rescue ArgumentError
  check 'cursor rejects an enumerable source', true
end

puts
if $failures.empty?
  puts 'ALL CHECKS PASSED'
  exit 0
else
  puts "#{$failures.size} FAILED: #{$failures.join(', ')}"
  exit 1
end



