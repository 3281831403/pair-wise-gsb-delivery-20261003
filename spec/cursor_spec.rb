# frozen_string_literal: true
require 'spec_helper'

describe Parallel::Cursor do
  TEXT = 'same-text'

  # a checkpoint left by a run that read positions 1,2,3 but only confirmed
  # 1 and 3; position 2 was dispatched and never settled
  def build_interrupted_cursor
    cursor = Parallel::Cursor.new
    items = [[1, TEXT], [2, TEXT], [3, TEXT]]
    cursor.dispatch(0, items[0])
    cursor.confirm(0, items[0], 'result-1')
    cursor.dispatch(1, items[1])
    cursor.dispatch(2, items[2])
    cursor.confirm(2, items[2], 'result-3')
    cursor.requeue_in_flight
    cursor.stop(Parallel::StopReason::WAITING)
    cursor
  end

  def replay_source
    [[1, TEXT], [2, TEXT], [3, TEXT], [4, TEXT]]
  end

  def thread_safe_producer(items)
    mutex = Mutex.new
    -> { mutex.synchronize { items.shift || Parallel::Stop } }
  end

  it "only advances the contiguous frontier and keeps the gap pending" do
    cursor = build_interrupted_cursor
    cursor.committed_index.should == 1
    cursor.pending.keys.should == [1]
    cursor.results[2].should == 'result-3'
    cursor.waiting?.should == true
    cursor.stop_reason.should == Parallel::StopReason::WAITING
  end

  it "keeps previously confirmed sequence numbers queryable" do
    cursor = build_interrupted_cursor
    cursor.results[0].should == 'result-1'
    cursor.results[2].should == 'result-3'
  end

  it "round-trips through Marshal" do
    cursor = Marshal.load(Marshal.dump(build_interrupted_cursor))
    cursor.committed_index.should == 1
    cursor.pending.keys.should == [1]
    cursor.in_flight.should be_empty
    cursor.results[2].should == 'result-3'
    cursor.stop_reason.should == Parallel::StopReason::WAITING
  end

  worker_modes = [0, 4]
  worker_modes.each do |workers|
    it "resumes from the pending position without reworking confirmed items (#{workers} threads)" do
      cursor = Marshal.load(Marshal.dump(build_interrupted_cursor))
      worked = []
      Parallel.map_with_cursor(
        thread_safe_producer(replay_source),
        cursor,
        in_threads: workers,
        with_index: true
      ) do |_item, index|
        worked << index
        sleep 0.001 if workers > 0
        "result-#{index + 1}"
      end

      worked.sort.should == [1, 3]
      worked.should_not include(0) # position 1 already committed
      worked.should_not include(2) # position 3 already confirmed
      cursor.results[0].should == 'result-1'
      cursor.results[2].should == 'result-3'
      cursor.results[3].should == 'result-4'
      cursor.pending.should be_empty
      cursor.complete?.should == true
      cursor.committed_index.should == 4
    end
  end

  it "does not let an identical payload replace an old committed position" do
    cursor = Marshal.load(Marshal.dump(build_interrupted_cursor))
    Parallel.map_with_cursor(
      thread_safe_producer(replay_source),
      cursor,
      in_threads: 0,
      with_index: true
    ) { |_item, index| "new-#{index}" }

    cursor.results[0].should == 'result-1'
    cursor.results[2].should == 'result-3'
  end

  it "records a waiting stop when the producer returns Parallel::Wait" do
    items = [Parallel::Wait, Parallel::Stop]
    mutex = Mutex.new
    cursor = Parallel::Cursor.new
    Parallel.map_with_cursor(
      -> { mutex.synchronize { items.shift } },
      cursor,
      in_threads: 0
    ) { |item| item }

    cursor.waiting?.should == true
    cursor.stop_reason.should == Parallel::StopReason::WAITING
    cursor.pending.should be_empty
  end

  it "rejects Parallel::Wait on a plain (non-cursor) map" do
    -> do
      Parallel.map(-> { Parallel::Wait }, in_threads: 0) { |x| x }
    end.should raise_error(ArgumentError)
  end

  it "still supports a producer returning Parallel::Stop without a cursor" do
    items = [1, 2, 3]
    mutex = Mutex.new
    Parallel.map(
      -> { mutex.synchronize { items.shift || Parallel::Stop } },
      in_threads: 2
    ) { |(item, _index)| item }.should == [1, 2, 3]
  end

  it "rejects an enumerable source" do
    -> do
      Parallel.map_with_cursor([1, 2, 3], Parallel::Cursor.new, in_threads: 0) { |x| x }
    end.should raise_error(ArgumentError)
  end

  it "works over a Queue producer" do
    queue = Queue.new
    Thread.new do
      [7, 8, Parallel::Stop].each { |value| queue.push(value) }
    end

    cursor = Parallel.map_with_cursor(queue, Parallel::Cursor.new, in_threads: 2) do |(item, _index)|
      item * 10
    end

    cursor.complete?.should == true
    cursor.results.values.sort.should == [70, 80]
  end

  it "supports each_with_cursor and keeps the cursor as source of truth" do
    cursor = Parallel::Cursor.new
    items = [1, 2]
    mutex = Mutex.new
    returned = Parallel.each_with_cursor(
      -> { mutex.synchronize { items.shift || Parallel::Stop } },
      cursor,
      in_threads: 0
    ) { |(item, _index)| item }

    returned.should == cursor
    cursor.complete?.should == true
    cursor.results.values.sort.should == [nil, nil] # results discarded by each
  end
end
