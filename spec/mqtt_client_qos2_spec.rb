# encoding: BINARY
# Encoding is set to binary, so that the binary packets aren't validated as UTF-8

$:.unshift(File.dirname(__FILE__))

require 'delegate'
require 'spec_helper'
require 'mqtt'

# A scripted, single-connection MQTT peer used to drive the client through
# deterministic acknowledgement scenarios. It records every packet in both
# directions (in order) and follows the per-packet rules of the handler given
# when it is created.
class ControlledPeer
  attr_reader :port, :address, :thread

  WireEntry = Struct.new(:direction, :packet)

  def initialize(&packet_handler)
    @packet_handler = packet_handler
    @wire = []
    @wire_mutex = Mutex.new
    @server = TCPServer.new('127.0.0.1', 0)
    @address = @server.addr[3]
    @port = @server.addr[1]
    @thread = Thread.new { run }
    @thread.abort_on_exception = true
  end

  def stop
    @client.close unless @client.nil? || @client.closed?
    @server.close unless @server.nil? || @server.closed?
    @thread.kill if @thread.alive?
  end

  # Ordered log of every packet seen on the connection (both directions)
  def wire
    @wire_mutex.synchronize { @wire.dup }
  end

  # Packets sent by the client, excluding the CONNECT/DISCONNECT management
  def client_packets
    wire.select { |entry| entry.direction == :in }.map(&:packet)
          .reject { |p| p.is_a?(MQTT::Packet::Connect) || p.is_a?(MQTT::Packet::Disconnect) }
  end

  # Packets sent by the peer
  def peer_packets
    wire.select { |entry| entry.direction == :out }.map(&:packet)
  end

  # Wait until the client has sent `count` data packets
  def wait_for_packets(count, timeout = 5)
    deadline = Time.now + timeout
    sleep 0.01 while client_packets.size < count && Time.now < deadline
    raise "timed out waiting for #{count} packets, got #{client_packets.size}" if
      client_packets.size < count
  end

  private

  def run
    @client = @server.accept
    loop do
      packet = MQTT::Packet.read(@client)
      record(:in, packet)
      instance_exec(packet, &@packet_handler)
    end
  rescue IOError, Errno::ECONNRESET, Errno::EPIPE, EOFError, MQTT::ProtocolException
    # The client closed the connection: nothing more to do
  end

  def send_packet(packet)
    record(:out, packet)
    @client.write(packet.to_s)
  end

  def record(direction, packet)
    @wire_mutex.synchronize { @wire << WireEntry.new(direction, packet) }
  end
end

# Socket wrapper that lets the PUBLISH through but fails the PUBREL write
class PubrelFailingSocket < SimpleDelegator
  def initialize(socket)
    super(socket)
    @socket = socket
  end

  def write(data)
    # 0x62 is the fixed header byte of a PUBREL packet
    raise Errno::ECONNRESET if data.getbyte(0) == 0x62

    @socket.write(data)
  end

  def close
    @socket.close
  end
end

describe 'MQTT::Client QoS 2 publishing' do
  let(:client) do
    MQTT::Client.new(peer.address, peer.port,
                     :keep_alive => 0, :ack_timeout => 5)
  end

  after(:each) do
    client.disconnect
  rescue MQTT::Exception, IOError, SystemCallError
    # The transport-error test deliberately leaves the socket unusable
  ensure
    peer.stop
  end

  describe 'a complete QoS 2 handshake alongside QoS 0 and QoS 1' do
    let(:peer) do
      ControlledPeer.new do |packet|
        case packet
        when MQTT::Packet::Connect
          send_packet(MQTT::Packet::Connack.new(:return_code => 0))
        when MQTT::Packet::Publish
          case packet.qos
          when 1
            send_packet(MQTT::Packet::Puback.new(:id => packet.id))
          when 2
            send_packet(MQTT::Packet::Pubrec.new(:id => packet.id))
          end
        when MQTT::Packet::Pubrel
          send_packet(MQTT::Packet::Pubcomp.new(:id => packet.id))
        end
      end
    end

    it 'runs PUBLISH -> PUBREC -> PUBREL -> PUBCOMP with one stable id' do
      client.connect
      # QoS 0 returns immediately without waiting for an acknowledgement
      client.publish('topic', 'qos0', false, 0)
      expect(client.publish('topic', 'qos1', false, 1)).not_to eq(-1)
      expect(client.publish('topic', 'qos2', false, 2)).not_to eq(-1)

      qos2_publish = peer.client_packets.find { |p| p.is_a?(MQTT::Packet::Publish) && p.qos == 2 }
      expect(qos2_publish).not_to be_nil

      # Full ordered exchange, in both directions
      expect(peer.wire.map { |entry| [entry.direction, entry.packet.class] }).to eq([
        [:in,  MQTT::Packet::Connect],
        [:out, MQTT::Packet::Connack],
        [:in,  MQTT::Packet::Publish], # QoS 0
        [:in,  MQTT::Packet::Publish], # QoS 1
        [:out, MQTT::Packet::Puback],
        [:in,  MQTT::Packet::Publish], # QoS 2
        [:out, MQTT::Packet::Pubrec],
        [:in,  MQTT::Packet::Pubrel],
        [:out, MQTT::Packet::Pubcomp]
      ])

      qos2_id = qos2_publish.id
      pubrel = peer.client_packets.find { |p| p.is_a?(MQTT::Packet::Pubrel) }
      pubrec = peer.peer_packets.find { |p| p.is_a?(MQTT::Packet::Pubrec) }
      pubcomp = peer.peer_packets.find { |p| p.is_a?(MQTT::Packet::Pubcomp) }
      expect(pubrel.id).to eq(qos2_id)
      expect(pubrec.id).to eq(qos2_id)
      expect(pubcomp.id).to eq(qos2_id)
    end
  end

  describe 'a QoS 1 and a QoS 2 publish in flight at the same time' do
    let(:peer) do
      ControlledPeer.new do |packet|
        case packet
        when MQTT::Packet::Connect
          send_packet(MQTT::Packet::Connack.new(:return_code => 0))
        when MQTT::Packet::Publish
          case packet.qos
          when 1
            # Finish the QoS 1 publish while the QoS 2 one is still waiting.
            # Only now (after the interleaved QoS 1 has completed) do we send
            # the probes and the delayed final PUBCOMP for the QoS 2 flow.
            qos2_id = client_packets.find { |p| p.is_a?(MQTT::Packet::Publish) && p.qos == 2 }.id
            send_packet(MQTT::Packet::Puback.new(:id => packet.id))
            # Wrong id / wrong phase probes: neither waiter may react
            send_packet(MQTT::Packet::Puback.new(:id => qos2_id))
            send_packet(MQTT::Packet::Pubrec.new(:id => 9999))
            send_packet(MQTT::Packet::Pubcomp.new(:id => 9999))
            # The real, delayed final acknowledgement
            send_packet(MQTT::Packet::Pubcomp.new(:id => qos2_id))
          when 2
            # Two PUBREC packets with the same id: the second one is a repeat
            send_packet(MQTT::Packet::Pubrec.new(:id => packet.id))
            send_packet(MQTT::Packet::Pubrec.new(:id => packet.id))
          end
        when MQTT::Packet::Pubrel
          # Nothing to do here: the duplicate PUBREC already triggered the
          # PUBREL retransmission, and PUBCOMP is sent later from the
          # QoS 1 handler so that QoS 1 finishes first.
        end
      end
    end

    it 'resends PUBREL on the duplicate PUBREC and only succeeds on PUBCOMP' do
      client.connect

      results = {}
      qos2_thread = Thread.new do
        results[:qos2] = client.publish('topic', 'qos2', false, 2)
      end
      peer.wait_for_packets(1)

      qos1_thread = Thread.new do
        results[:qos1] = client.publish('topic', 'qos1', false, 1)
      end

      qos1_thread.join(5)
      qos2_thread.join(5)
      expect(qos1_thread).not_to be_alive
      expect(qos2_thread).not_to be_alive

      # The applications only learn the outcome at the correct point
      expect(results[:qos1]).not_to eq(-1)
      expect(results[:qos2]).not_to eq(-1)

      qos2_id = peer.client_packets.find { |p| p.is_a?(MQTT::Packet::Publish) && p.qos == 2 }.id
      qos1_id = peer.client_packets.find { |p| p.is_a?(MQTT::Packet::Publish) && p.qos == 1 }.id

      # First PUBREL plus the retransmission triggered by the duplicate PUBREC
      pubrels = peer.client_packets.select { |p| p.is_a?(MQTT::Packet::Pubrel) }
      expect(pubrels.size).to eq(2)
      expect(pubrels.map(&:id).uniq).to eq([qos2_id])

      # The QoS 2 PUBLISH and both PUBREL packets keep the original packet id
      qos2_transaction = peer.client_packets.select do |p|
        p.is_a?(MQTT::Packet::Pubrel) ||
          (p.is_a?(MQTT::Packet::Publish) && p.qos == 2)
      end
      expect(qos2_transaction.map(&:id).uniq).to eq([qos2_id])

      # Two PUBREC packets with the same id were sent by the peer
      pubrecs = peer.peer_packets.select { |p| p.is_a?(MQTT::Packet::Pubrec) && p.id == qos2_id }
      expect(pubrecs.size).to eq(2)

      # Result ordering on the wire: the QoS 1 PUBACK arrived before the
      # PUBCOMP that finally completed the QoS 2 publish
      wire = peer.wire
      qos1_puback = wire.index { |e| e.direction == :out &&
                                     e.packet.is_a?(MQTT::Packet::Puback) &&
                                     e.packet.id == qos1_id }
      pubcomp_index = wire.index { |e| e.direction == :out &&
                                       e.packet.is_a?(MQTT::Packet::Pubcomp) &&
                                       e.packet.id == qos2_id }
      expect(qos1_puback).not_to be_nil
      expect(pubcomp_index).not_to be_nil
      expect(qos1_puback).to be < pubcomp_index
    end
  end

  describe 'a transport error after PUBREL has been sent' do
    let(:peer) do
      ControlledPeer.new do |packet|
        case packet
        when MQTT::Packet::Connect
          send_packet(MQTT::Packet::Connack.new(:return_code => 0))
        when MQTT::Packet::Publish
          send_packet(MQTT::Packet::Pubrec.new(:id => packet.id)) if packet.qos == 2
        end
      end
    end

    it 'fails the publish and does not resurrect it on a late PUBCOMP' do
      client.connect
      # Swap in a socket that errors as soon as the client tries to send PUBREL
      real_socket = client.instance_variable_get(:@socket)
      client.instance_variable_set(:@socket, PubrelFailingSocket.new(real_socket))

      outcome = client.publish('topic', 'qos2', false, 2)
      expect(outcome).to eq(-1)

      # Only the original PUBLISH reached the peer; the PUBREL write failed
      expect(peer.client_packets.map(&:class)).to eq([MQTT::Packet::Publish])
      failed_id = peer.client_packets.first.id

      # Simulate a completion packet arriving late: the failed transaction
      # must not be treated as a success, and no other waiter may consume it
      late_pubcomp = MQTT::Packet::Pubcomp.new(:id => failed_id)
      expect do
        client.send(:handle_packet, late_pubcomp)
      end.not_to change { client.instance_variable_get(:@pubacks) }

      # The failed id is gone from the bookkeeping
      expect(client.instance_variable_get(:@publish_states)).not_to have_key(failed_id)

      # Restore the real socket so disconnect can shut down cleanly
      client.instance_variable_set(:@socket, real_socket)
    end
  end
end
