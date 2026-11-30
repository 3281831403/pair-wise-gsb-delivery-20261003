# frozen_string_literal: true

class FakeInstrumenter
  Metric = Struct.new(:name, :payload)

  def initialize
    @metrics = Hash.new {|h, k| h[k] = [] }
  end

  def metrics_for(name)
    @metrics[name]
  end

  def instrument(name, payload = {})
    yield if block_given?
    @metrics[name] << Metric.new(name, payload)
  end
end

# A controllable stand-in for the synchronous producer. Produced messages are
# buffered; each delivery attempt is announced on a queue so the test can
# observe the exact ordering and coverage of deliveries, and the outcome of
# every attempt is scripted by the test. Mirrors the real producer in that
# failed deliveries keep their messages in the buffer and empty buffers are
# not delivered at all.
class ScriptedSyncProducer
  def initialize
    @buffer = []
    @scripts = Queue.new
    @attempts = Queue.new
    @deliveries = []
    @deliveries_mutex = Mutex.new
    @shutdown = false
  end

  def produce(value, **)
    @buffer << value
    nil
  end

  def buffer_size
    @buffer.size
  end

  def deliver_messages
    return if @buffer.empty?

    @attempts << @buffer.dup
    script = @scripts.pop

    if script.is_a?(Exception)
      # Like the real producer, failed messages stay in the buffer.
      raise script
    end

    @deliveries_mutex.synchronize { @deliveries << @buffer.dup }
    @buffer = []

    nil
  end

  # Scripts the outcome of the next delivery attempt: pass nothing (or any
  # non-exception) for success, or an exception to make the delivery fail.
  def script_delivery!(outcome = :succeed)
    @scripts << outcome
  end

  # Blocks until the background worker attempts a delivery, returning the
  # messages covered by that attempt.
  def next_delivery_attempt
    @attempts.pop
  end

  def deliveries
    @deliveries_mutex.synchronize { @deliveries.dup }
  end

  def shutdown
    @shutdown = true
  end

  def shutdown?
    @shutdown
  end

  def to_s
    "scripted-sync-producer"
  end
end

describe Kafka::AsyncProducer do
  let(:sync_producer) { double(:sync_producer, produce: nil, shutdown: nil, deliver_messages: nil) }
  let(:log) { StringIO.new }
  let(:logger) { Logger.new(log) }
  let(:instrumenter) { FakeInstrumenter.new }

  let(:async_producer) {
    Kafka::AsyncProducer.new(
      sync_producer: sync_producer,
      instrumenter: instrumenter,
      max_retries: 2,
      retry_backoff: 0.2,
      logger: logger,
    )
  }

  describe "#deliver_messages" do
    it "instruments the error after failing to deliver buffered messages" do
      allow(sync_producer).to receive(:buffer_size) { 42 }
      allow(sync_producer).to receive(:deliver_messages) { raise Kafka::DeliveryFailed.new("something happened", []) }

      async_producer.produce("hello", topic: "greetings")
      async_producer.deliver_messages
      sleep 0.2 # wait for worker to call deliver_messages
      async_producer.shutdown

      metric = instrumenter.metrics_for("error.async_producer").first
      expect(metric.payload[:error]).to be_a(Kafka::DeliveryFailed)
    end
  end

  describe "#shutdown" do
    it "delivers buffered messages" do
      async_producer.produce("hello", topic: "greetings")
      async_producer.shutdown

      expect(sync_producer).to have_received(:deliver_messages)
    end

    it "instruments a failure to deliver buffered messages" do
      allow(sync_producer).to receive(:buffer_size) { 42 }
      allow(sync_producer).to receive(:deliver_messages) { raise Kafka::Error, "uh-oh!" }

      async_producer.produce("hello", topic: "greetings")
      async_producer.shutdown

      expect(log.string).to include "Failed to deliver messages during shutdown: uh-oh!"

      metric = instrumenter.metrics_for("drop_messages.async_producer").first
      expect(metric.payload[:message_count]).to eq 42
    end
  end

  describe "#produce" do
    it "delivers buffered messages" do
      async_producer.produce("hello", topic: "greetings")
      sleep 0.2 # wait for worker to call produce

      expect(sync_producer).to have_received(:produce)

      async_producer.shutdown
    end

    it "retries until configured max_retries" do
      allow(sync_producer).to receive(:produce) {raise Kafka::BufferOverflow}

      async_producer.produce("hello", topic: "greetings")
      sleep 0.3 # wait for all retries to be done

      expect(log.string).to include "Failed to asynchronously produce messages due to BufferOverflow"

      metric = instrumenter.metrics_for("error.async_producer").first
      expect(metric.payload[:error]).to be_a(Kafka::BufferOverflow)
      expect(sync_producer).to have_received(:produce).exactly(3).times

      async_producer.shutdown
    end

    it "requires `topic` to be a String" do
      expect {
        async_producer.produce("hello", topic: :topic)
      }.to raise_exception(NoMethodError, /to_str/)
    end
  end

  describe "#flush" do
    let(:sync_producer) { ScriptedSyncProducer.new }

    def queue_size
      async_producer.instance_variable_get(:@queue).size
    end

    def wait_until(timeout: 5)
      deadline = Time.now + timeout
      until yield
        raise "timed out waiting for condition" if Time.now > deadline

        sleep 0.01
      end
    end

    it "waits for the covered messages to be delivered" do
      async_producer.produce("A", topic: "greetings")

      result = nil
      waiter = Thread.new { result = async_producer.flush }

      expect(sync_producer.next_delivery_attempt).to eq ["A"]
      expect(result).to be_nil # still waiting while the delivery is in flight

      sync_producer.script_delivery!
      waiter.join(5)

      expect(result).to be_delivered
      expect(sync_producer.deliveries).to eq [["A"]]

      async_producer.shutdown
    end

    it "keeps #deliver_messages asynchronous" do
      async_producer.produce("A", topic: "greetings")

      # Returns immediately even though the background delivery blocks on the
      # scripted sender.
      expect(async_producer.deliver_messages).to be_nil

      expect(sync_producer.next_delivery_attempt).to eq ["A"]
      sync_producer.script_delivery!

      wait_until { sync_producer.deliveries == [["A"]] }
      async_producer.shutdown
    end

    it "resolves each flush with the outcome of the prefix enqueued before it" do
      # Queue A, flush-1, B, flush-2, C in that order.
      async_producer.produce("A", topic: "greetings")
      first_result = nil
      first_waiter = Thread.new { first_result = async_producer.flush }

      # The worker is now blocked delivering A on behalf of flush-1, so the
      # flush-1 token is known to have entered the queue.
      expect(sync_producer.next_delivery_attempt).to eq ["A"]

      async_producer.produce("B", topic: "greetings")
      second_result = nil
      second_waiter = Thread.new { second_result = async_producer.flush }

      # Let A succeed; the worker then buffers B and attempts flush-2's
      # delivery, proving flush-2 entered the queue before we enqueue C.
      sync_producer.script_delivery!
      expect(sync_producer.next_delivery_attempt).to eq ["B"]

      async_producer.produce("C", topic: "greetings")

      # The first waiter completed as soon as A was confirmed, without
      # waiting for B's outcome.
      first_waiter.join(5)
      expect(first_result).to be_delivered
      expect(second_result).to be_nil

      # Make B's delivery fail with a real error.
      failure = Kafka::DeliveryFailed.new("boom", [])
      sync_producer.script_delivery!(failure)

      # The second waiter gets the failure of B's prefix without waiting for C.
      second_waiter.join(5)
      expect(second_result).to be_failed
      expect(second_result.error).to eq(failure)
      expect(sync_producer.deliveries).to eq [["A"]]

      # The asynchronous error reporting still fires.
      metric = instrumenter.metrics_for("error.async_producer").first
      expect(metric.payload[:error]).to eq(failure)

      # C (and the still-buffered B) can still be delivered afterwards.
      third_result = nil
      third_waiter = Thread.new { third_result = async_producer.flush }
      expect(sync_producer.next_delivery_attempt).to eq ["B", "C"]
      sync_producer.script_delivery!
      third_waiter.join(5)

      expect(third_result).to be_delivered
      expect(sync_producer.deliveries).to eq [["A"], ["B", "C"]]

      async_producer.shutdown
    end

    it "only ends the wait on timeout and attributes later records to a later flush" do
      async_producer.produce("A", topic: "greetings")
      first_result = nil
      first_waiter = Thread.new { first_result = async_producer.flush(timeout: 0.2) }

      # The worker is blocked delivering A on behalf of the first flush.
      expect(sync_producer.next_delivery_attempt).to eq ["A"]

      # The first waiter times out; the flush itself stays in the queue.
      first_waiter.join(5)
      expect(first_result).to be_timed_out

      # From the application, produce more and issue a new flush.
      async_producer.produce("D", topic: "greetings")
      second_result = nil
      second_waiter = Thread.new { second_result = async_producer.flush }

      # Let the first (timed-out) flush's delivery complete: A is delivered
      # exactly once, and the new flush only covers the still-pending D.
      sync_producer.script_delivery!
      expect(sync_producer.next_delivery_attempt).to eq ["D"]
      sync_producer.script_delivery!

      second_waiter.join(5)
      expect(second_result).to be_delivered
      expect(sync_producer.deliveries).to eq [["A"], ["D"]]

      async_producer.shutdown
    end

    it "resolves pending flush waiters when the producer is shut down" do
      async_producer.produce("A", topic: "greetings")
      first_result = nil
      first_waiter = Thread.new { first_result = async_producer.flush }
      expect(sync_producer.next_delivery_attempt).to eq ["A"]
      sync_producer.script_delivery!
      first_waiter.join(5)
      expect(first_result).to be_delivered

      async_producer.produce("B", topic: "greetings")
      second_result = nil
      second_waiter = Thread.new { second_result = async_producer.flush }
      expect(sync_producer.next_delivery_attempt).to eq ["B"]

      # Shut down while flush-2's delivery is blocked, then enqueue another
      # flush behind the shutdown marker.
      shutdown_thread = Thread.new { async_producer.shutdown }
      wait_until { queue_size >= 1 } # shutdown marker queued
      third_result = nil
      third_waiter = Thread.new { third_result = async_producer.flush }
      wait_until { queue_size >= 2 } # shutdown marker + flush-3 token

      sync_producer.script_delivery!

      second_waiter.join(5)
      third_waiter.join(5)
      shutdown_thread.join(5)

      # flush-2 was processed before the shutdown and delivered normally,
      # while flush-3 was terminated without a delivery.
      expect(second_result).to be_delivered
      expect(third_result).to be_aborted
      expect(sync_producer.deliveries).to eq [["A"], ["B"]]
      expect(sync_producer).to be_shutdown
    end

    it "resolves all flush waiters when the worker crashes" do
      async_producer.produce("A", topic: "greetings")
      first_result = nil
      first_waiter = Thread.new { first_result = async_producer.flush }
      expect(sync_producer.next_delivery_attempt).to eq ["A"]

      second_result = nil
      second_waiter = Thread.new { second_result = async_producer.flush }
      wait_until { queue_size >= 1 } # flush-2 token queued behind

      crash = RuntimeError.new("kaboom")
      sync_producer.script_delivery!(crash)

      first_waiter.join(5)
      second_waiter.join(5)

      # The in-flight flush gets the failure; the still-queued flush gets a
      # distinguishable termination result carrying the crash.
      expect(first_result).to be_failed
      expect(first_result.error).to eq(crash)
      expect(second_result).to be_aborted
      expect(second_result.error).to eq(crash)
      expect(sync_producer).to be_shutdown
    end
  end
end
