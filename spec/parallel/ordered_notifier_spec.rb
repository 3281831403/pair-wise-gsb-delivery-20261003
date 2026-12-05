# frozen_string_literal: true
require 'spec_helper'

describe Parallel::OrderedNotifier do
  def build_notifier(**options, &sender)
    described_class.new(**options, &sender)
  end

  it "requires a sender block" do
    expect { described_class.new }.to raise_error(ArgumentError)
  end

  it "rejects unknown failure policies" do
    expect { described_class.new(failure_policy: :nope) { nil } }
      .to raise_error(ArgumentError)
  end

  it "delivers notifications in input order even when results finish out of order" do
    sent = []
    notifier = build_notifier { |item, index, result| sent << [index, item, result] }

    notifier.call("B", 1, "rB")
    notifier.status(1).should == :pending
    notifier.pending.should == [1]
    sent.should == []

    notifier.call("A", 0, "rA")
    sent.should == [[0, "A", "rA"], [1, "B", "rB"]]
    notifier.statuses.should == { 0 => :delivered, 1 => :delivered }
    notifier.pending.should == []
  end

  it "keeps the buffered result when the notification fails and retries without recomputing" do
    attempts = 0
    sent = []
    notifier = build_notifier do |_item, index, _result|
      attempts += 1
      raise "boom" if index.zero? && attempts == 1
      sent << index
      "ok-#{index}"
    end

    notifier.call("B", 1, "rB")
    notifier.call("A", 0, "rA")

    notifier.last_error.message.should == "boom"
    notifier.pending.should == [0, 1]
    notifier.result(0).should == "rA"
    notifier.result(1).should == "rB"

    receipt = notifier.redeliver(0)
    notifier.pending.should == []
    sent.should == [0, 1]
    receipt.should be_a(described_class::Receipt)
    receipt.confirmation.should == "ok-0"
    notifier.receipts.keys.sort.should == [0, 1]
  end

  it "releases a buffered slot only after the notification is confirmed" do
    attempts = 0
    notifier = build_notifier do
      attempts += 1
      raise "once" if attempts == 1
      :confirmed
    end

    notifier.call("only", 0, "result")
    notifier.buffered_size.should == 1
    notifier.pending.should == [0]

    notifier.redeliver(0)
    notifier.buffered_size.should == 0
    notifier.pending.should == []
    notifier.receipt(0).confirmation.should == :confirmed
  end

  it "returns the stored receipt for an already delivered id and never resends" do
    calls = 0
    notifier = build_notifier { calls += 1; "ok" }
    notifier.call("a", 0, "r")
    original = notifier.receipt(0)

    notifier.redeliver(0).should equal(original)
    notifier.redeliver(0).confirmation.should == "ok"
    calls.should == 1
  end

  it "rejects redelivery of a buffered id that is not the current head" do
    notifier = build_notifier { |_item, index, _result| raise "x" if index.zero? }
    notifier.call("B", 1, "rB")
    notifier.call("A", 0, "rA")

    expect { notifier.redeliver(1) }
      .to raise_error(described_class::OutOfOrderRedelivery)
  end

  it "raises for ids that were never buffered or delivered" do
    notifier = build_notifier { nil }
    expect { notifier.result(99) }.to raise_error(described_class::UnknownDelivery)
    expect { notifier.receipt(99) }.to raise_error(described_class::UnknownDelivery)
  end

  it "can redeliver the head without an explicit id" do
    attempts = 0
    notifier = build_notifier do |_item, index, _result|
      attempts += 1
      raise "boom" if index.zero? && attempts == 1
      "ok-#{index}"
    end
    notifier.call("A", 0, "rA")
    notifier.call("B", 1, "rB")

    notifier.redeliver.confirmation.should == "ok-0"
    notifier.pending.should == []
  end

  describe "failure_policy: :stop" do
    it "flags shutdown on the first failure while keeping every result queryable" do
      attempts = 0
      notifier = described_class.new(failure_policy: :stop) do |_item, index, _result|
        attempts += 1
        raise "stop" if index.zero? && attempts == 1
      end
      notifier.call("B", 1, "rB")
      notifier.call("A", 0, "rA")

      notifier.should be_stopped
      notifier.pending.should == [0, 1]
      notifier.result(0).should == "rA"
      notifier.result(1).should == "rB"
      notifier.status(0).should == :pending

      notifier.redeliver(0)
      notifier.pending.should == []
      notifier.receipts.keys.sort.should == [0, 1]
    end
  end

  describe "Parallel.map integration" do
    it "separates computation from delivery and supports ordered, exactly-once redelivery" do
      computed = []
      delivered = []
      attempts = 0
      notifier = described_class.new do |_item, index, _result|
        delivered << index
        raise "notify fail" if index.zero? && (attempts += 1) == 1
        "delivered-#{index}"
      end

      results = Parallel.map(["A", "B"], in_threads: 2, notifier: notifier) do |item|
        computed << item
        sleep 0.1 if item == "A" # let B finish first
        "computed-#{item}"
      end

      results.should == ["computed-A", "computed-B"]
      notifier.pending.should == [0, 1]
      notifier.last_error.message.should == "notify fail"

      notifier.redeliver(0)
      delivered.should == [0, 0, 1]
      computed.sort.should == ["A", "B"]
      notifier.receipts.keys.sort.should == [0, 1]
      notifier.receipt(1).confirmation.should == "delivered-1"
    end

    it "shuts down new work on failure but retains computed results" do
      ran = []
      notifier = described_class.new(failure_policy: :stop) do |_item, index, _result|
        raise "boom" if index.zero?
      end

      Parallel.map((0..5).to_a, in_threads: 3, notifier: notifier) do |i|
        ran << i
        sleep 0.05
        i * 10
      end

      notifier.should be_stopped
      ran.size.should < 6
      notifier.pending.each { |id| notifier.result(id).should == id * 10 }
    end

    it "keeps raising the original error for a plain finish callback" do
      expect do
        Parallel.map([1], in_threads: 1, finish: ->(*) { raise "legacy boom" }) { 1 }
      end.to raise_error(RuntimeError, "legacy boom")
    end

    it "cannot combine :notifier with :finish" do
      notifier = described_class.new { nil }
      expect do
        Parallel.map([1], in_threads: 1, notifier: notifier, finish: -> { }) { 1 }
      end.to raise_error(ArgumentError)
    end
  end
end
