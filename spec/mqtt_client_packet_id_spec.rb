# encoding: BINARY
# Encoding is set to binary, so that the binary packets aren't validated as UTF-8

$:.unshift(File.dirname(__FILE__))

require 'spec_helper'
require 'mqtt'

# A minimal, deterministic stand-in for a broker over a socket pair.
#
# PUBACK delivery can be paused so that tests can deterministically exercise
# the boundary where an acknowledgement races with the client side timeout.
class PausableBroker
  attr_reader :publishes, :pubacks_sent

  def initialize(socket)
    @socket = socket
    @paused = false
    @publishes = []
    @pubacks_sent = []
    @mutex = Mutex.new
    @running = true
    @thread = Thread.new { run }
  end

  def pause_pubacks
    @mutex.synchronize { @paused = true }
  end

  def resume_pubacks
    @mutex.synchronize { @paused = false }
  end

  def paused?
    @mutex.synchronize { @paused }
  end

  # Read every packet the client has sent so far without blocking
  def drain
    loop do
      break if IO.select([@socket], [], [], 0).nil?
      packet = MQTT::Packet.read(@socket)
      handle(packet)
    end
  end

  def stop
    @running = false
    @thread.join(2)
    @socket.close unless @socket.closed?
  end

  private

  def run
    while @running
      ready = IO.select([@socket], [], [], 0.1)
      next if ready.nil?
      packet = MQTT::Packet.read(@socket)
      handle(packet)
    end
  rescue IOError, IO::TimeoutError,
         Errno::ECONNRESET, Errno::ECONNABORTED, Errno::EPIPE,
         MQTT::ProtocolException
    # Peer went away or closed cleanly: nothing more to read
  end

  def handle(packet)
    case packet
    when MQTT::Packet::Publish
      @publishes << packet
      return if packet.qos.zero?
      # Hold the acknowledgement back while paused, otherwise reply at once
      sleep 0.01 while @mutex.synchronize { @paused } && @running
      send_puback(packet.id)
    when MQTT::Packet::Disconnect
      @running = false
    end
  end

  def send_puback(id)
    @socket.write(MQTT::Packet::Puback.new(:id => id).to_s)
    @pubacks_sent << id
  end
end

describe 'MQTT::Client QoS 1 publish lifecycle and packet identifier ownership' do
  let(:client) do
    MQTT::Client.new(:host => 'localhost', :ack_timeout => 1.0, :keep_alive => 0)
  end

  # Connect the client to one end of a socket pair and return the broker end.
  # No real network connection is opened: the socket is injected directly.
  def attach_client(client)
    client_socket, broker_socket = UNIXSocket.pair
    client.instance_variable_set(:@socket, client_socket)
    client.instance_variable_set(:@connection_generation, 1)
    start_reader(client, 1)
    [client_socket, PausableBroker.new(broker_socket)]
  end

  # Mirror the read thread that Client#connect starts, capturing the generation
  def start_reader(client, generation)
    thread = Thread.new do
      Thread.current[:parent] = Thread.main
      client.send(:receive_packet, generation) while client.connected?
    end
    client.instance_variable_set(:@read_thread, thread)
    thread
  end

  # Swap in a fresh socket pair + broker, exactly like a clean reconnect
  def reconnect(client)
    @broker&.stop
    new_socket, broker_socket = UNIXSocket.pair
    @broker = PausableBroker.new(broker_socket)
    client.instance_variable_set(:@socket, new_socket)
    generation = client.instance_variable_get(:@connection_generation)
    start_reader(client, generation)
    @client_socket = new_socket
    [new_socket, @broker, generation]
  end

  after(:each) do
    @broker.stop if @broker.is_a?(PausableBroker)
    client.disconnect(false) if client.connected?
    @client_socket&.close unless @client_socket&.closed?
  end

  def pubacks
    client.instance_variable_get(:@pubacks)
  end

  def tombstones
    client.instance_variable_get(:@tombstoned_ids)
  end

  describe 'identifier allocation' do
    it 'starts the identifier space at 1' do
      expect(client.send(:next_packet_id)).to eq(1)
    end

    it 'assigns consecutive identifiers' do
      expect(client.send(:next_packet_id)).to eq(1)
      expect(client.send(:next_packet_id)).to eq(2)
      expect(client.send(:next_packet_id)).to eq(3)
    end

    it 'wraps around after 65535' do
      client.instance_variable_set(:@last_packet_id, 0xfffe)
      expect(client.send(:next_packet_id)).to eq(0xffff)
      expect(client.send(:next_packet_id)).to eq(1)
    end

    it 'keeps walking past 65535 and skips identifiers still owned by waiters' do
      @client_socket, @broker = attach_client(client)

      # id 1 keeps waiting: give it a deadline far beyond this test
      @broker.pause_pubacks
      client.ack_timeout = 30
      waiting = Thread.new { client.publish('topic', 'one', false, 1) }
      sleep 0.1 until pubacks.key?(1)

      # id 2 is published with a short timeout and times out
      client.ack_timeout = 0.3
      timed_out = Thread.new { client.publish('topic', 'two', false, 1) }
      sleep 0.1 until pubacks.key?(2)
      expect(timed_out.value).to eq(-1)
      sleep 0.05 until tombstones.key?(2)

      # Continue allocating after 65535: neither 1 nor 2 may be handed out
      client.instance_variable_set(:@last_packet_id, 0xffff)
      expect(client.send(:next_packet_id)).to eq(3)

      # A fresh scan over the whole space also avoids both reserved ids
      client.instance_variable_set(:@last_packet_id, 0)
      expect(client.send(:next_packet_id)).to eq(3)

      # The id 1 publish is still parked on its own waiter and has not returned
      expect(waiting).to be_alive
      expect(pubacks.keys).to eq([1])
      expect(tombstones.keys).to eq([2])

      # When the broker finally acknowledges id 1, only that call returns
      @broker.resume_pubacks
      expect(waiting.value).not_to eq(-1)
      sleep 0.1 until pubacks.empty?
    end

    it 'skips tombstoned identifiers when wrapping around' do
      client.instance_variable_set(:@last_packet_id, 0xffff)
      client.instance_variable_set(:@tombstoned_ids, 1 => true)
      expect(client.send(:next_packet_id)).to eq(2)
    end

    it 'raises an observable exception when every identifier is exhausted' do
      # Fill the whole identifier space with tombstones without creating
      # 65535 real queues and socket writes
      tombstones = (1..0xffff).each_with_object({}) { |id, hash| hash[id] = true }
      client.instance_variable_set(:@tombstoned_ids, tombstones)

      expect {
        client.send(:next_packet_id)
      }.to raise_error(MQTT::PacketIdExhaustedException)
    end

    it 'does not consume identifiers for QoS 0 publishes' do
      @client_socket, @broker = attach_client(client)
      client.publish('topic', 'payload', false, 0)
      expect(client.instance_variable_get(:@last_packet_id)).to eq(0)
      expect(client.send(:next_packet_id)).to eq(1)
    end
  end

  describe 'a QoS 1 publish that is acknowledged' do
    it 'returns a non-timeout result and releases its identifier' do
      @client_socket, @broker = attach_client(client)
      result = client.publish('topic', 'payload', false, 1)

      expect(result).not_to eq(-1)
      expect(pubacks).to be_empty
      expect(tombstones).to be_empty
      expect(@broker.publishes.map(&:id)).to eq([1])
    end

    it 'removes the waiter exactly once when the PUBACK arrives' do
      @client_socket, @broker = attach_client(client)
      client.publish('topic', 'payload', false, 1)

      # A duplicate/late PUBACK for the now free identifier must not raise
      expect {
        client.send(:handle_packet, MQTT::Packet::Puback.new(:id => 1))
      }.not_to raise_error
      expect(pubacks).to be_empty
    end
  end

  describe 'a QoS 1 publish that times out' do
    it 'returns -1 and tombstones its identifier for a possible late PUBACK' do
      @client_socket, @broker = attach_client(client)
      @broker.pause_pubacks

      result = client.publish('topic', 'payload', false, 1)

      expect(result).to eq(-1)
      expect(pubacks).to be_empty
      expect(tombstones).to eq(1 => true)
    end

    it 'does not let a late PUBACK for an old request satisfy a current publish' do
      @client_socket, @broker = attach_client(client)
      @broker.pause_pubacks

      # First request gets id 1 and times out
      first = Thread.new { client.publish('topic', 'first', false, 1) }
      sleep 0.1 until pubacks.key?(1)
      expect(first.value).to eq(-1)
      sleep 0.05 until tombstones.key?(1)
      expect(client.instance_variable_get(:@last_packet_id)).to eq(1)

      # The late PUBACK for old id 1 arrives: it must only clear the tombstone
      client.send(:handle_packet, MQTT::Packet::Puback.new(:id => 1))
      expect(tombstones).to be_empty
      expect(pubacks).to be_empty

      # With the tombstone gone, id 1 is allocatable again. Rewind the cursor
      # so the new publish deterministically reuses it.
      client.instance_variable_set(:@last_packet_id, 0)
      current = Thread.new { client.publish('topic', 'second', false, 1) }
      sleep 0.1 until pubacks.key?(1)
      expect(current).to be_alive

      client.send(:handle_packet, MQTT::Packet::Puback.new(:id => 1))
      expect(current.value).not_to eq(-1)
      expect(pubacks).to be_empty
    end

    it 'recycles an identifier only after the late PUBACK clears the tombstone' do
      @client_socket, @broker = attach_client(client)
      @broker.pause_pubacks

      expect(client.publish('topic', 'first', false, 1)).to eq(-1)
      expect(tombstones).to eq(1 => true)

      # While tombstoned, allocation starts at the next identifier
      expect(client.send(:next_packet_id)).to eq(2)

      client.send(:handle_packet, MQTT::Packet::Puback.new(:id => 1))
      client.instance_variable_set(:@last_packet_id, 0)
      expect(client.send(:next_packet_id)).to eq(1)
    end
  end

  describe 'the acknowledgement/timeout boundary' do
    it 'ends in exactly one success state when the PUBACK wins the race' do
      @client_socket, @broker = attach_client(client)
      @broker.pause_pubacks

      publish = Thread.new { client.publish('topic', 'payload', false, 1) }
      sleep 0.1 until pubacks.key?(1)

      # Acknowledge just before the timeout can expire, then allow time to pass
      client.send(:handle_packet, MQTT::Packet::Puback.new(:id => 1))
      sleep client.ack_timeout + 0.5

      expect(publish.value).not_to eq(-1)
      expect(publish).not_to be_alive
      expect(pubacks).to be_empty
      expect(tombstones).to be_empty
    end

    it 'ends in exactly one timeout state when the timeout wins the race' do
      @client_socket, @broker = attach_client(client)
      @broker.pause_pubacks

      publish = Thread.new { client.publish('topic', 'payload', false, 1) }
      sleep 0.1 until pubacks.key?(1)
      expect(publish.value).to eq(-1)

      # The late acknowledgement cannot resurrect the finished call
      client.send(:handle_packet, MQTT::Packet::Puback.new(:id => 1))
      sleep 0.1

      expect(publish).not_to be_alive
      expect(pubacks).to be_empty
      expect(tombstones).to be_empty
    end

    it 'never reports both success and timeout for one call' do
      @client_socket, @broker = attach_client(client)
      client.ack_timeout = 0.4
      outcomes = Array.new(12) do
        @broker.pause_pubacks
        publish = Thread.new { client.publish('topic', 'payload', false, 1) }
        sleep 0.02 until pubacks.length == 1
        id = pubacks.keys.first

        # Fire the PUBACK at a random point relative to the timeout deadline
        Thread.new do
          sleep(rand * client.ack_timeout)
          client.send(:handle_packet, MQTT::Packet::Puback.new(:id => id))
        end
        result = publish.value
        @broker.resume_pubacks
        # Wait for any tombstone left by a timeout to be cleared by the late ack
        sleep 0.05 until tombstones.empty?
        result
      end

      # Each call returned exactly once: either the -1 timeout or a positive
      # number of bytes written after a successful acknowledgement.
      expect(outcomes).to all(be_a(Integer))
      expect(outcomes.select { |outcome| outcome == -1 }.length +
             outcomes.select { |outcome| outcome > 0 }.length).to eq(outcomes.length)
      expect(pubacks).to be_empty
      expect(tombstones).to be_empty
    end
  end

  describe 'a publish whose packet cannot be written' do
    it 'releases the identifier immediately and does not tombstone it' do
      @client_socket, @broker = attach_client(client)
      # Stop the reader first: this test exercises the write failure path,
      # not the read thread's own socket-error handling.
      client.instance_variable_get(:@read_thread).kill
      @client_socket.close

      expect {
        client.publish('topic', 'payload', false, 1)
      }.to raise_error(MQTT::NotConnectedException)

      expect(pubacks).to be_empty
      expect(tombstones).to be_empty
      # No late PUBACK can arrive for an unwritten packet: id 1 is free again
      client.instance_variable_set(:@last_packet_id, 0)
      expect(client.send(:next_packet_id)).to eq(1)
    end
  end

  describe 'a connection that closes while publishes are waiting' do
    it 'releases every waiter with -1 without leaving tombstones behind' do
      @client_socket, @broker = attach_client(client)
      @broker.pause_pubacks

      first = Thread.new { client.publish('topic', 'one', false, 1) }
      second = Thread.new { client.publish('topic', 'two', false, 1) }
      sleep 0.1 until pubacks.length == 2

      client.send(:handle_close)

      expect(first.value).to eq(-1)
      expect(second.value).to eq(-1)
      expect(pubacks).to be_empty
      expect(tombstones).to be_empty
    end
  end

  describe 'reconnecting with a fresh identifier space' do
    it 'does not let read events from the old socket touch new waiters' do
      old_socket, @broker = attach_client(client)

      # A publish waits on the first connection
      @broker.pause_pubacks
      old_waiter = Thread.new { client.publish('topic', 'old', false, 1) }
      sleep 0.1 until pubacks.key?(1)
      old_generation = client.instance_variable_get(:@connection_generation)

      # Tear down the old broker, then cleanly disconnect: the waiter is
      # released and the identifier space is reset for the reconnect.
      @broker.stop
      client.disconnect(false)
      old_socket.close unless old_socket.closed?
      expect(old_waiter.value).to eq(-1)

      _new_socket, _new_broker, new_generation = reconnect(client)
      expect(new_generation).to eq(old_generation + 1)

      # An event stamped with the old generation must be ignored
      client.send(:handle_packet, MQTT::Packet::Puback.new(:id => 1), old_generation)
      expect(pubacks).to be_empty

      # New interaction starts from identifier 1 and completes normally
      result = client.publish('topic', 'new', false, 1)
      expect(result).not_to eq(-1)
      expect(@broker.publishes.map(&:id)).to eq([1])
    end

    it 'starts reconnected publishes at identifier 1' do
      @client_socket, @broker = attach_client(client)
      client.publish('topic', 'first', false, 1)
      expect(client.instance_variable_get(:@last_packet_id)).to eq(1)

      # disconnect(false) already resets the identifier space for reconnect
      @broker.stop
      client.disconnect(false)

      reconnect(client)

      client.publish('topic', 'second', false, 1)
      expect(@broker.publishes.map(&:id)).to eq([1])
    end
  end
end
