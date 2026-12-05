# frozen_string_literal: true
require 'spec_helper'

class WorkerRowsSerializer
  def initialize(rows)
    @rows = rows.dup
  end

  def dump(value, io)
    io << value
  end

  def load(_io)
    @rows.shift || raise(EOFError)
  end
end

describe Parallel::Worker do
  def build_worker(rows, **options)
    writes = []
    [Parallel::Worker.new(nil, writes, 0, WorkerRowsSerializer.new(rows), **options), writes]
  end

  it "keeps the old wire format when receipts are not requested" do
    rows = [
      { id: 99, value: "old-format" },
      { id: 100, value: "next-format" }
    ]
    worker, writes = build_worker(rows, receipt: false)

    worker.work([:item, 0]).should == rows.first
    writes.should == [[:item, 0]]
    worker.write_sequence.should == 1
  end

  it "skips a late confirmed receipt for an earlier job" do
    stale = { id: 7, value: "old" }
    current = { id: 8, value: "current" }
    worker, writes = build_worker([stale, current])

    worker.work([8, "go"]).should == current
    writes.should == [[8, "go"]]
    worker.write_sequence.should == 1
    worker.last_confirmed_id.should == 8
    worker.late_receipts.should == [stale]
  end

  it "says which job is still missing when the channel closes after only stale receipts" do
    stale = { id: 7, value: "old" }
    worker, = build_worker([stale])

    error = begin
      worker.work([8, "go"])
      nil
    rescue Parallel::MissingResult => e
      e
    end

    error.should be_a(Parallel::MissingResult)
    error.job_id.should == 8
    error.last_confirmed_id.should == 7
    error.write_sequence.should == 1
    error.message.should include "job 8 not received"
  end

  it "treats a returned string that looks like a status word as data" do
    worker, = build_worker(["EOF", "8"])

    worker.work([8, "go"]).should == "EOF"
    worker.work([9, "go"]).should == "8"
  end

  it "rejects a receipt version it does not understand" do
    worker, = build_worker([{ id: 8, value: "current", version: 2 }])

    lambda { worker.work([8, "go"]) }.should raise_error(SecurityError, /receipt version/)
  end

  it "raises an exception carried by the matching receipt" do
    exception = RuntimeError.new("boom")
    receipt = { id: 8, value: Parallel::ExceptionWrapper.new(exception) }
    worker, = build_worker([receipt])

    lambda { worker.work([8, "go"]) }.should raise_error(RuntimeError, "boom")
  end
end
