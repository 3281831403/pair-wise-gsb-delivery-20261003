# frozen_string_literal: true

describe Kafka::MessageBuffer do
  let(:buffer) { Kafka::MessageBuffer.new }

  describe "#concat" do
    it "adds the messages to the buffer" do
      buffer.concat(["foo"], topic: "foo", partition: 0)

      expect(buffer.size).to eq 1
      expect(buffer.bytesize).to eq 3
    end

    it "handles empty arrays" do
      buffer.concat([], topic: "foo", partition: 0)

      expect(buffer.size).to eq 0
      expect(buffer.bytesize).to eq 0
    end
  end

  describe "#clear_messages" do
    it "clears messages for the given topic and partition" do
      buffer.concat(["yolo"], topic: "x", partition: 0)
      buffer.clear_messages(topic: "x", partition: 0)

      expect(buffer.size).to eq 0
    end

    it "handles clearing a topic that's not in the buffer" do
      buffer.clear_messages(topic: "x", partition: 0)

      expect(buffer.size).to eq 0
    end

    it "handles clearing a partition that's not in the buffer" do
      buffer.concat(["yolo"], topic: "x", partition: 0)
      buffer.clear_messages(topic: "x", partition: 1)

      expect(buffer.size).to eq 1
    end
  end

  describe "#size" do
    it "returns the number of messages in the buffer" do
      buffer.concat(["a", "b", "c"], topic: "bar", partition: 3)
      buffer.concat(["a", "b", "c"], topic: "bar", partition: 1)

      expect(buffer.size).to eq 6
    end

    it "keeps track of how many messages have been cleared" do
      buffer.concat(["a", "b", "c"], topic: "bar", partition: 3)
      buffer.concat(["a", "b", "c"], topic: "bar", partition: 1)
      buffer.clear_messages(topic: "bar", partition: 3)

      expect(buffer.size).to eq 3
    end

    it "buffers messages quickly", performance: true do
      num_topics = 20
      num_partitions = 20
      num_messages = 10_000

      (1...num_messages).each do |i|
        topic = num_topics % i
        partition = num_partitions % i

        buffer.write("hello", topic: topic, partition: partition)
      end

      expect { buffer.size }.to perform_at_least(10000).ips
    end
  end

  describe "#bytesize" do
    it "returns the bytesize of the messages in the buffer" do
      buffer.write(value: "foo", key: "bar", topic: "yolos", partition: 1)
      buffer.write(value: "baz", key: "bim", topic: "yolos", partition: 1)

      expect(buffer.bytesize).to eq 12
    end

    it "keeps track of concatenations" do
      message = Kafka::Protocol::Message.new(value: "baz", key: "bim")

      buffer.write(value: "foo", key: "bar", topic: "yolos", partition: 1)
      buffer.concat([message], topic: "yolos", partition: 1)

      expect(buffer.bytesize).to eq 12
    end

    it "keeps track of when messages are cleared" do
      buffer.write(value: "foo", key: "bar", topic: "yolos", partition: 1)
      buffer.write(value: "baz", key: "bim", topic: "yolos", partition: 2)

      buffer.clear_messages(topic: "yolos", partition: 1)

      expect(buffer.bytesize).to eq 6
    end

    it "is reset when #clear is called" do
      buffer.write(value: "baz", key: "bim", topic: "yolos", partition: 2)
      buffer.clear

      expect(buffer.bytesize).to eq 0
    end
  end

  describe "#messages_for" do
    it "returns an empty collection for a partition that hasn't been written to" do
      expect(buffer.messages_for(topic: "t", partition: 3)).to eq []
    end

    it "does not create an entry for a partition that hasn't been written to" do
      buffer.messages_for(topic: "t", partition: 3)

      expect(buffer.empty?).to eq true
      expect(buffer.size).to eq 0
      expect(buffer.bytesize).to eq 0
      expect(buffer.to_h).to eq({})
      expect { |block| buffer.each(&block) }.not_to yield_control
    end

    it "keeps repeated lookups of a missing partition side-effect free" do
      3.times { buffer.messages_for(topic: "t", partition: 3) }

      expect(buffer.empty?).to eq true
      expect(buffer.size).to eq 0
    end

    it "returns the pending messages in buffer order" do
      buffer.write(value: "A", key: nil, topic: "t", partition: 4)
      buffer.write(value: "B", key: nil, topic: "t", partition: 4)

      expect(buffer.messages_for(topic: "t", partition: 4).map(&:value)).to eq ["A", "B"]
    end

    it "returns a copy that can be reordered and filtered without affecting the buffer" do
      buffer.write(value: "A", key: nil, topic: "t", partition: 4)
      buffer.write(value: "B", key: nil, topic: "t", partition: 4)

      messages = buffer.messages_for(topic: "t", partition: 4)
      messages.reverse!
      messages.pop
      messages << :external

      expect(buffer.size).to eq 2
      expect(buffer.messages_for(topic: "t", partition: 4).map(&:value)).to eq ["A", "B"]
    end

    it "returns copies of the records, so mutating them doesn't affect the buffer" do
      buffer.write(value: "A", key: "key-a", topic: "t", partition: 4, headers: { "color" => "red" })

      message = buffer.messages_for(topic: "t", partition: 4).first
      message.value << "-mutated"
      message.key << "-mutated"
      message.headers["color"] << "-mutated"
      message.headers["extra"] = "leaked"

      pending = buffer.messages_for(topic: "t", partition: 4).first

      expect(pending.value).to eq "A"
      expect(pending.key).to eq "key-a"
      expect(pending.headers).to eq("color" => "red")
      expect(buffer.bytesize).to eq 6
    end

    it "distinguishes the same partition number across topics" do
      buffer.write(value: "A", key: nil, topic: "t1", partition: 0)
      buffer.write(value: "B", key: nil, topic: "t2", partition: 0)

      expect(buffer.messages_for(topic: "t1", partition: 0).map(&:value)).to eq ["A"]
      expect(buffer.messages_for(topic: "t2", partition: 0).map(&:value)).to eq ["B"]
      expect(buffer.messages_for(topic: "t1", partition: 1)).to eq []
      expect(buffer.size).to eq 2
    end
  end

  describe "#each" do
    it "yields each non-empty topic/partition with a copy of its messages" do
      buffer.write(value: "A", key: nil, topic: "t", partition: 4)
      buffer.write(value: "B", key: nil, topic: "t", partition: 4)
      buffer.write(value: "C", key: nil, topic: "other", partition: 0)

      entries = []
      buffer.each { |topic, partition, messages| entries << [topic, partition, messages.map(&:value)] }

      expect(entries).to eq [
        ["t", 4, ["A", "B"]],
        ["other", 0, ["C"]],
      ]
    end

    it "doesn't yield partitions that were only looked up" do
      buffer.messages_for(topic: "t", partition: 3)

      expect { |block| buffer.each(&block) }.not_to yield_control
    end

    it "doesn't allow mutating the yielded collection to affect the buffer" do
      buffer.write(value: "A", key: nil, topic: "t", partition: 4)

      buffer.each do |_topic, _partition, messages|
        messages.clear
        messages << :external
      end

      expect(buffer.size).to eq 1
      expect(buffer.messages_for(topic: "t", partition: 4).map(&:value)).to eq ["A"]
    end

    it "returns an enumerator when no block is given" do
      buffer.write(value: "A", key: nil, topic: "t", partition: 4)

      expect(buffer.each.map { |topic, partition, messages| [topic, partition, messages.size] }).to eq [
        ["t", 4, 1],
      ]
    end
  end

  describe "#to_h" do
    it "returns a copy that can be modified without touching the buffer" do
      buffer.write(value: "A", key: nil, topic: "t", partition: 4)

      copy = buffer.to_h
      copy["t"][4].clear
      copy["t"][99] = [:external]

      expect(buffer.size).to eq 1
      expect(buffer.messages_for(topic: "t", partition: 4).map(&:value)).to eq ["A"]
      expect(buffer.to_h.keys).to eq ["t"]
      expect(buffer.to_h["t"].keys).to eq [4]
    end
  end

  describe "#snapshot" do
    it "is empty for an empty buffer" do
      expect(buffer.snapshot.empty?).to eq true
      expect(buffer.snapshot.size).to eq 0
    end

    it "retains the buffered messages after they're cleared from the live buffer" do
      buffer.write(value: "A", key: nil, topic: "t", partition: 4)
      buffer.write(value: "B", key: nil, topic: "t", partition: 4)

      snapshot = buffer.snapshot

      # The sender extracts and acknowledges the batch.
      buffer.clear_messages(topic: "t", partition: 4)

      expect(snapshot.empty?).to eq false
      expect(snapshot.size).to eq 2
      expect(snapshot.messages_for(topic: "t", partition: 4).map(&:value)).to eq ["A", "B"]
      expect(buffer.messages_for(topic: "t", partition: 4)).to eq []
    end

    it "doesn't see messages that are enqueued after it was taken" do
      buffer.write(value: "A", key: nil, topic: "t", partition: 4)
      snapshot = buffer.snapshot

      buffer.write(value: "C", key: nil, topic: "t", partition: 4)

      expect(snapshot.messages_for(topic: "t", partition: 4).map(&:value)).to eq ["A"]
    end

    it "doesn't see failures that are retried into the live buffer" do
      buffer.write(value: "A", key: nil, topic: "t", partition: 4)
      buffer.write(value: "B", key: nil, topic: "t", partition: 4)
      snapshot = buffer.snapshot

      # The sender extracted the batch, only B was acknowledged, and A was
      # re-enqueued for a retry.
      buffer.clear_messages(topic: "t", partition: 4)
      buffer.write(value: "C", key: nil, topic: "t", partition: 4)
      buffer.write(value: "A", key: nil, topic: "t", partition: 4)

      expect(snapshot.map { |topic, partition, messages| [topic, partition, messages.map(&:value)] }).to eq [
        ["t", 4, ["A", "B"]],
      ]
      expect(buffer.messages_for(topic: "t", partition: 4).map(&:value)).to eq ["C", "A"]
      expect(buffer.size).to eq 2
    end

    it "is not affected by mutating the snapshot" do
      buffer.write(value: "A", key: "key-a", topic: "t", partition: 4, headers: { "color" => "red" })

      snapshot = buffer.snapshot
      snapshot.messages_for(topic: "t", partition: 4).first.value << "-mutated"
      snapshot.messages_for(topic: "t", partition: 4).first.headers["color"] << "-mutated"
      snapshot.clear

      expect(buffer.size).to eq 1
      expect(buffer.messages_for(topic: "t", partition: 4).first.value).to eq "A"
      expect(buffer.messages_for(topic: "t", partition: 4).first.headers).to eq("color" => "red")
    end

    it "exposes a consistent generation through enumeration, size and pending deliveries" do
      buffer.write(value: "A", key: nil, topic: "t1", partition: 0)
      buffer.write(value: "B", key: nil, topic: "t2", partition: 0)

      snapshot = buffer.snapshot

      entries = snapshot.map { |topic, partition, messages| [topic, partition, messages.size] }
      pending = ["t1", "t2"].map { |topic| snapshot.messages_for(topic: topic, partition: 0).size }

      expect(entries).to eq [["t1", 0, 1], ["t2", 0, 1]]
      expect(entries.map(&:last).reduce(0, :+)).to eq snapshot.size
      expect(pending.reduce(0, :+)).to eq snapshot.size
      expect(snapshot.bytesize).to eq 2
    end

    it "reports an empty buffer consistently across repeated queries" do
      snapshot = buffer.snapshot

      2.times do
        expect(snapshot.empty?).to eq true
        expect(snapshot.size).to eq 0
        expect(snapshot.bytesize).to eq 0
        expect(snapshot.to_h).to eq({})
        expect(snapshot.messages_for(topic: "t", partition: 0)).to eq []
        expect(snapshot.each.to_a).to eq []
      end
    end

    it "keeps the two topics with the same partition number separate" do
      buffer.write(value: "A", key: nil, topic: "t1", partition: 0)
      buffer.write(value: "B", key: nil, topic: "t2", partition: 0)

      snapshot = buffer.snapshot

      expect(snapshot.messages_for(topic: "t1", partition: 0).map(&:value)).to eq ["A"]
      expect(snapshot.messages_for(topic: "t2", partition: 0).map(&:value)).to eq ["B"]
      expect(snapshot.size).to eq 2
    end
  end
end
