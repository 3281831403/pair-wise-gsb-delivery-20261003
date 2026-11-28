# frozen_string_literal: true

require 'spec_helper'

# A socket whose first send is accepted by the operating system and whose second
# send raises a write error. It mirrors the local system-call boundary the
# receipt is allowed to report on.
class ScriptedWriteSocket
  attr_reader :sent, :calls

  def initialize
    @sent = []
    @calls = 0
  end

  def send(message, *_)
    @calls += 1
    raise SocketError, 'simulated write failure' if @calls == 2

    # dup: the MessageBuffer reuses and clears the same string after writing
    @sent << message.dup
    message.bytesize
  end

  def connect(*); end

  def close; end
end

describe 'Synchronous flush receipt' do
  let(:socket) { ScriptedWriteSocket.new }
  let(:connection) { Datadog::Statsd::UDPConnection.new('localhost', 1234) }
  let(:serializer) { Datadog::Statsd::Serialization::Serializer.new }

  before do
    # hand the connection the scripted socket without opening a real one
    connection.instance_variable_set(:@socket, socket)
  end

  def build_buffer(pool_size: 1)
    Datadog::Statsd::MessageBuffer.new(
      connection,
      max_payload_size: 1_024,
      max_pool_size: pool_size,
      serializer: serializer,
    )
  end

  describe 'the multi-threaded Sender' do
    subject(:sender) { Datadog::Statsd::Sender.new(build_buffer(pool_size: 1), queue_size: 8).tap(&:start) }

    after { sender.stop }

    it 'matches one OS acceptance and one write failure to the two real sends' do
      sender.add('first.metric:1|c')
      sender.add('second.metric:1|c')

      receipt = sender.flush(sync: true)

      # exactly two real system calls happened: one accepted, one failed
      expect(socket.calls).to eq 2
      expect(socket.sent).to eq ['first.metric:1|c']

      expect(receipt).to be_a(Datadog::Statsd::FlushReceipt)
      expect(receipt.packets_sent).to eq 1
      expect(receipt.packets_dropped_writer).to eq 1
      expect(receipt.packets_dropped_queue).to eq 0
      expect(receipt.bytes_sent).to eq 'first.metric:1|c'.bytesize
      expect(receipt.bytes_dropped_writer).to eq 'second.metric:1|c'.bytesize
      expect(receipt.packets_total).to eq 2
    end

    it 'does not fold a metric submitted from another thread afterwards into the receipt' do
      sender.add('first.metric:1|c')
      sender.add('second.metric:1|c')

      receipt = sender.flush(sync: true)
      before = receipt.to_h

      # a submission from another thread after the flush must not change it
      Thread.new { sender.add('later.metric:1|c') }.join
      sender.rendez_vous

      expect(receipt.to_h).to eq before
      expect(receipt.packets_sent).to eq 1
      expect(receipt.packets_dropped_writer).to eq 1
      expect(receipt.packets_dropped_queue).to eq 0
    end

    it 'reports each synchronous flush as a fresh local window' do
      sender.add('first.metric:1|c')
      sender.add('second.metric:1|c')

      first = sender.flush(sync: true)
      expect(first.packets_sent).to eq 1
      expect(first.packets_dropped_writer).to eq 1

      # a later submission belongs to the next window, not the first receipt
      Thread.new { sender.add('later.metric:1|c') }.join
      second = sender.flush(sync: true)

      expect(second.packets_sent).to eq 1
      expect(second.packets_dropped_writer).to eq 0
      expect(first.packets_sent).to eq 1
      expect(first.packets_dropped_writer).to eq 1
    end

    it 'returns nil for an asynchronous flush' do
      sender.add('first.metric:1|c')

      expect(sender.flush(sync: false)).to be_nil
    end
  end

  describe 'the single-threaded SingleThreadSender' do
    subject(:sender) do
      # a large queue keeps messages queued until #flush, so every local write
      # happens inside the synchronous flush the receipt describes
      Datadog::Statsd::SingleThreadSender.new(build_buffer(pool_size: 1), queue_size: 100).tap(&:start)
    end

    after { sender.stop }

    it 'matches one OS acceptance and one write failure to the two real sends' do
      sender.add('first.metric:1|c')
      sender.add('second.metric:1|c')

      receipt = sender.flush(sync: true)

      expect(socket.calls).to eq 2
      expect(socket.sent).to eq ['first.metric:1|c']
      expect(receipt.packets_sent).to eq 1
      expect(receipt.packets_dropped_writer).to eq 1
      expect(receipt.packets_dropped_queue).to eq 0
    end
  end

  describe 'the public client' do
    it 'returns a receipt from a synchronous flush' do
      good = FakeUDPSocket.new(copy_message: true)
      allow(UDPSocket).to receive(:new).and_return(good)
      allow(Socket).to receive(:new).and_return(good)

      statsd = Datadog::Statsd.new('localhost', 1234, telemetry_enable: false, origin_detection: false)

      statsd.increment('ok.metric')
      receipt = statsd.flush(sync: true)
      expect(receipt).to be_a(Datadog::Statsd::FlushReceipt)
      expect(receipt.packets_sent).to eq 1
      expect(receipt.packets_dropped_writer).to eq 0
      expect(receipt.packets_dropped_queue).to eq 0

      statsd.close
    end

    it 'returns nil from an asynchronous flush' do
      good = FakeUDPSocket.new(copy_message: true)
      allow(UDPSocket).to receive(:new).and_return(good)
      allow(Socket).to receive(:new).and_return(good)

      statsd = Datadog::Statsd.new('localhost', 1234, telemetry_enable: false, origin_detection: false)

      statsd.increment('async.metric')
      expect(statsd.flush(sync: false)).to be_nil

      statsd.close
    end
  end
end

describe 'Synchronous flush receipt queue-full attribution' do
  let(:socket) { ScriptedWriteSocket.new }
  let(:connection) { Datadog::Statsd::UDPConnection.new('localhost', 1234) }
  let(:serializer) { Datadog::Statsd::Serialization::Serializer.new }

  before { connection.instance_variable_set(:@socket, socket) }

  it 'reports messages rejected by a full local queue independently of writer outcomes' do
    buffer = Datadog::Statsd::MessageBuffer.new(
      connection,
      max_payload_size: 1_024,
      max_pool_size: 10_000,
      serializer: serializer,
    )
    sender = Datadog::Statsd::Sender.new(buffer, queue_size: 1)

    # Deterministic setup without a live companion thread: an "alive" thread so
    # #add does not try to restart, and a queue that always reports itself full.
    sender.instance_variable_set(:@sender_thread, instance_double(Thread, alive?: true))
    full_queue = instance_double(Queue, length: 999, :<< => true)
    sender.instance_variable_set(:@message_queue, full_queue)

    sender.add('overflow.metric:1|c')

    receipt = sender.receipt.snapshot_and_reset
    expect(receipt.packets_dropped_queue).to eq 1
    expect(receipt.bytes_dropped_queue).to eq 'overflow.metric:1|c'.bytesize
    # the writer/acceptance counters stay untouched by a queue rejection
    expect(receipt.packets_sent).to eq 0
    expect(receipt.packets_dropped_writer).to eq 0
  end
end
