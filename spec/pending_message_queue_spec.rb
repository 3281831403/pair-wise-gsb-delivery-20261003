# frozen_string_literal: true

require "thread"

describe Kafka::PendingMessageQueue do
  let(:queue) { Kafka::PendingMessageQueue.new }

  def message(value, key: nil)
    Kafka::PendingMessage.new(
      value: value,
      key: key,
      headers: {},
      topic: "greetings",
      partition: nil,
      partition_key: nil,
      create_time: Time.now,
    )
  end

  def queue_state(queue)
    values = []
    queue.each {|message| values << message.value }

    [queue.size, queue.bytesize, values]
  end

  describe "#write" do
    it "tracks the number of messages and their bytesize" do
      queue.write(message("old", key: "k"))
      queue.write(message("keep"))

      expect(queue.size).to eq 2
      expect(queue.bytesize).to eq 8
      expect(queue).to_not be_empty
    end
  end

  describe "#replace" do
    it "serves the previous messages until the new batch has been fully enumerated" do
      queue.write(message("old"))
      queue.write(message("keep"))

      source = [message("x"), message("y")].each
      paused = Queue.new
      resume = Queue.new

      batch = Enumerator.new do |yielder|
        yielder << source.next
        paused << true
        resume.pop

        loop { yielder << source.next }
      rescue StopIteration
        # Enumeration finished.
      end

      replacer = Thread.new { queue.replace(batch) }
      paused.pop

      # While the enumeration is paused, the old messages are still the current queue.
      expect(queue_state(queue)).to eq [2, 7, ["old", "keep"]]

      resume << true
      replacer.join

      expect(queue_state(queue)).to eq [2, 2, ["x", "y"]]
    end

    it "keeps messages written during a successful replacement, appended after the new batch" do
      queue.write(message("old"))

      source = [message("x")].each
      paused = Queue.new
      resume = Queue.new

      batch = Enumerator.new do |yielder|
        yielder << source.next
        paused << true
        resume.pop

        loop { yielder << source.next }
      rescue StopIteration
        # Enumeration finished.
      end

      replacer = Thread.new { queue.replace(batch) }
      paused.pop

      queue.write(message("live"))

      resume << true
      replacer.join

      # The live message appears exactly once, after the new batch.
      expect(queue_state(queue)).to eq [2, 5, ["x", "live"]]
    end

    it "keeps the old messages and any live message when the enumeration fails" do
      queue.write(message("old"))
      queue.write(message("keep"))

      failure = Class.new(StandardError)

      source = [message("x")].each
      paused = Queue.new
      resume = Queue.new

      batch = Enumerator.new do |yielder|
        yielder << source.next
        paused << true
        resume.pop

        raise failure, "enumeration failed"
      end

      replacer = Thread.new do
        begin
          queue.replace(batch)
        rescue => e
          e
        end
      end

      paused.pop

      queue.write(message("live"))

      resume << true
      error = replacer.value

      # The original exception is reported, untouched.
      expect(error).to be_a(failure)
      expect(error.message).to eq "enumeration failed"

      # Both the old messages and the live message are preserved.
      expect(queue_state(queue)).to eq [3, 11, ["old", "keep", "live"]]
    end

    it "consumes a one-shot enumerator exactly once, in order" do
      yielded = []

      batch = Enumerator.new do |yielder|
        ["y", "zz"].each do |value|
          yielded << value
          yielder << message(value)
        end
      end

      queue.replace(batch)

      # Two messages, three bytes, in the order the enumerator produced them.
      expect(queue_state(queue)).to eq [2, 3, ["y", "zz"]]

      # The batch isn't kept around to be enumerated a second time.
      expect(yielded).to eq ["y", "zz"]
    end

    it "does not leave a partially replaced batch behind when a record is bad" do
      queue.write(message("safe"))

      expect {
        queue.replace([message("y"), Object.new])
      }.to raise_error(NoMethodError)

      expect(queue_state(queue)).to eq [1, 4, ["safe"]]
    end

    it "retries with a fresh one-shot enumerator after a failure" do
      queue.write(message("old"))

      begin
        queue.replace(Enumerator.new {|yielder| yielder << message("y"); raise "nope" })
      rescue RuntimeError
        # Expected; the queue is untouched.
      end

      expect(queue_state(queue)).to eq [1, 3, ["old"]]

      yielded = []
      retry_batch = Enumerator.new do |yielder|
        ["y", "zz"].each do |value|
          yielded << value
          yielder << message(value)
        end
      end

      queue.replace(retry_batch)

      # Only the new batch, consumed once, with no leftovers from the failed replace.
      expect(yielded).to eq ["y", "zz"]
      expect(queue_state(queue)).to eq [2, 3, ["y", "zz"]]
    end
  end
end
