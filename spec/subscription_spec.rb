# frozen_string_literal: true

describe NATS::Subscription do
  describe "#enqueue_processing" do
    subject(:sub) do
      described_class.new.tap do |s|
        s.callback = proc {}
        s.pending_queue = Queue.new
      end
    end

    let(:executor) { Concurrent::ImmediateExecutor.new }

    it "keeps the concurrency permit count intact when the queue is empty" do
      sub.enqueue_processing(executor)

      expect(sub.concurrency_semaphore.available_permits).to eq(1)
    end
  end

  describe "pending bytes limit" do
    subject(:sub) do
      described_class.new.tap do |s|
        s.pending_queue = Queue.new
        s.pending_bytes_limit = 4
        s.pending_msgs_limit = 10
        s.wait_for_msgs_cond = s.new_cond
      end
    end

    def msg(data)
      NATS::Msg.new(subject: "hello", data: data)
    end

    it "counts bytes, not characters, and rejects a message that does not fit" do
      expect(sub.dispatch(msg("中"))).to be_nil
      expect(sub.dispatch(msg("ab"))).to be_a(NATS::IO::SlowConsumer)

      expect(sub.pending_bytes_of(msg("中"))).to eq(3)
      expect(sub.pending_size).to eq(3)
      expect(sub.pending_queue.size).to eq(1)
      expect(sub.pending_rejected).to eq(1)
      expect(sub.pending_bytes_rejected).to eq(1)
    end

    it "keeps the accepted messages in order and frees their bytes when next_msg takes them" do
      sub.dispatch(msg("中"))
      sub.dispatch(msg("ab"))

      expect(sub.next_msg(timeout: 0.1).data).to eql("中")
      expect(sub.pending_size).to eq(0)

      expect(sub.dispatch(msg("xy"))).to be_nil
      expect(sub.pending_size).to eq(2)
      expect(sub.pending_bytes_rejected).to eq(1)
      expect(sub.next_msg(timeout: 0.1).data).to eql("xy")
    end

    it "holds any number of messages when no limit is set" do
      sub.pending_bytes_limit = nil
      sub.pending_msgs_limit = nil

      messages = Array.new(20) { |i| msg("#{i}") }
      expect(messages.map { |m| sub.dispatch(m) }).to all(be_nil)
      expect(sub.pending_size).to eq(messages.sum { |m| m.data.bytesize })
      expect(sub.pending_rejected).to eq(0)
    end

    it "gives each subscription limits of its own, on the same subject" do
      other = described_class.new
      other.pending_queue = Queue.new
      other.pending_bytes_limit = 6

      expect(sub.dispatch(msg("中"))).to be_nil
      expect(sub.dispatch(msg("ab"))).to be_a(NATS::IO::SlowConsumer)

      expect(other.dispatch(msg("中"))).to be_nil
      expect(other.dispatch(msg("ab"))).to be_nil
      expect(other.dispatch(msg("xy"))).to be_a(NATS::IO::SlowConsumer)

      expect(sub.pending_stats).to include(messages: 1, bytes: 3, rejected: 1)
      expect(other.pending_stats).to include(messages: 2, bytes: 5, rejected: 1)
    end

    it "frees the bytes of a message as the consumer takes it, not as it comes" do
      sub.dispatch(msg("中"))

      taken = Queue.new
      consumer = Thread.new do
        taken << [sub.next_msg(timeout: 1).data, sub.pending_stats]
      end
      consumer.join(5)

      expect(taken.pop).to eql(["中", {messages: 0, bytes: 0, rejected: 0, bytes_rejected: 0}])
      expect(sub.dispatch(msg("xy"))).to be_nil
      expect(sub.dispatch(msg("zz"))).to be_nil
      expect(sub.dispatch(msg("qq"))).to be_a(NATS::IO::SlowConsumer)
      expect(sub.pending_stats).to include(messages: 2, bytes: 4, rejected: 1)
    end

    it "keeps the accounting right when a consumer takes messages as they come" do
      sub.dispatch(msg("中")) # 3 of the 4 bytes

      rounds = 20
      taken = Queue.new
      consumer = Thread.new do
        rounds.times do
          taken << (begin
            sub.next_msg(timeout: 0.5).data
          rescue NATS::Timeout
            :timeout
          end)
        end
      end
      receipts = Array.new(rounds) { sub.dispatch(msg("ab")) }
      consumer.join(5)
      consumed = Array.new(taken.size) { taken.pop }

      accepted = receipts.count(&:nil?)
      consumed_bytes = consumed.reject { |d| d == :timeout }.sum(&:bytesize)

      # Whatever the interleaving, the bytes held are those of the messages
      # taken in, minus those the consumer took out.
      expect(sub.pending_size).to eq(3 + accepted * 2 - consumed_bytes)
      expect(sub.pending_size).to be <= 4
      # Nothing is lost or read twice: rejected, taken and still waiting add up.
      expected = 1 + accepted + receipts.count { |e| e.is_a?(NATS::IO::SlowConsumer) }
      expect(consumed.count { |d| d != :timeout } + sub.pending_queue.size).to eq(1 + accepted)
      expect(expected).to eq(1 + rounds)
      expect(sub.pending_rejected).to eq(receipts.count { |e| e.is_a?(NATS::IO::SlowConsumer) })
      expect(sub.pending_bytes_rejected).to eq(sub.pending_rejected)
    end

    it "raises NATS::Timeout on an empty wait, then drains what it accepted" do
      sub.pending_bytes_limit = 6
      %w[aa bb cc dd].each { |d| sub.dispatch(msg(d)) }
      expect(sub.pending_size).to eq(6)
      expect(sub.pending_bytes_rejected).to eq(1)

      taken = Array.new(3) { sub.next_msg(timeout: 0.1).data }
      expect(taken).to eql(%w[aa bb cc])
      expect { sub.next_msg(timeout: 0.05) }.to raise_error(NATS::Timeout)
      expect(sub.pending_stats).to include(messages: 0, bytes: 0, rejected: 1, bytes_rejected: 1)

      # The rejected message was never queued, so it is not drained either.
      expect(sub.dispatch(msg("xy"))).to be_nil
      expect(sub.next_msg(timeout: 0.1).data).to eql("xy")
      expect(sub.pending_stats).to include(messages: 0, bytes: 0, rejected: 1, bytes_rejected: 1)
    end

    it "reports the rejected message to the connection without holding its lock" do
      client = NATS::IO::Client.new
      sub.nc = client
      sub.sid = 1
      client.instance_variable_get(:@subs)[1] = sub

      notifications = []
      client.on_error do |e, s|
        snapshot = s.pending_stats
        notifications << {error: e.class.name, owned: client.mon_owned?, stats: snapshot}
        # Reading and dequeuing from the error callback must not deadlock:
        # the connection holds no lock that the queue needs.
        notifications.last[:taken] = s.next_msg(timeout: 0.2).data
      end

      client.send(:process_msg, "hello", 1, nil, "中", nil)
      client.send(:process_msg, "hello", 1, nil, "ab", nil)
      client.send(:process_msg, "hello", 1, nil, "xy", nil)

      expect(notifications).to eql([{
        error: "NATS::IO::SlowConsumer",
        owned: false,
        stats: {messages: 1, bytes: 3, rejected: 1, bytes_rejected: 1},
        taken: "中"
      }])
      # The rejected "ab" is gone, and the callback made room for "xy".
      expect(sub.pending_stats).to include(messages: 1, bytes: 2, rejected: 1, bytes_rejected: 1)
      expect(client.last_error).to be_a(NATS::IO::SlowConsumer)
    end
  end
end
