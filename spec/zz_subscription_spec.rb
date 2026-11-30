$:.unshift(File.dirname(__FILE__))

require 'spec_helper'
require 'mqtt'
require 'timeout'

# A local MQTT peer whose answers are driven explicitly by the test, so that
# the order in which acknowledgements arrive is fully deterministic.
class ControlledPeer
  attr_reader :port, :received

  def initialize
    @server = TCPServer.new('127.0.0.1', 0)
    @port = @server.addr[1]
    @received = Queue.new
    @client = nil
    @thread = Thread.new { serve }
  end

  # Wait for a client to connect and acknowledge its CONNECT
  def wait_until_connected(timeout = 5)
    Timeout.timeout(timeout) do
      sleep(0.01) while @client.nil?
    end
    write(MQTT::Packet::Connack.new(:return_code => 0))
  end

  # Read the next packet sent by the client (CONNECT is not queued)
  def next_packet(timeout = 5)
    Timeout.timeout(timeout) { @received.pop }
  end

  # Read packets until one matches the given block
  def next_matching(timeout = 5)
    Timeout.timeout(timeout) do
      loop do
        packet = @received.pop
        return packet if yield(packet)
      end
    end
  end

  def write(packet)
    @client.write(packet.to_s)
  end

  # Drop the connection without sending anything further
  def abort_connection
    @client.close unless @client.nil? || @client.closed?
  end

  def stop
    @thread.kill if @thread && @thread.alive?
    @server.close unless @server.closed?
    @client.close unless @client.nil? || @client.closed?
  end

  private

  def serve
    @client = @server.accept
    loop do
      packet = MQTT::Packet.read(@client)
      @received << packet unless packet.is_a?(MQTT::Packet::Connect)
      break if packet.is_a?(MQTT::Packet::Disconnect)
    end
  rescue ::Exception
    nil
  end
end

describe "subscribing and waiting for the broker's answer" do
  before(:each) do
    @peer = ControlledPeer.new
    @client = MQTT::Client.new('127.0.0.1', @peer.port, :keep_alive => 0, :ack_timeout => 1)
  end

  after(:each) do
    @client.disconnect(false) if @client.connected?
    @peer.stop
  end

  def connect
    connector = Thread.new { @client.connect('sub-test') }
    @peer.wait_until_connected
    connector.join(5)
    expect(@client).to be_connected
  end

  def suback(id, codes)
    MQTT::Packet::Suback.new(:id => id, :return_codes => codes)
  end

  it "matches out of order answers to the request that they belong to" do
    connect

    results = {}
    a = Thread.new { results[:a] = @client.subscribe_and_wait('west' => 0, 'east' => 1) }
    packet_a = @peer.next_packet
    expect(packet_a.topics).to eq([['west', 0], ['east', 1]])

    b = Thread.new { results[:b] = @client.subscribe_and_wait('ops') }
    packet_b = @peer.next_packet
    expect(packet_b.topics).to eq([['ops', 0]])
    expect(packet_b.id).not_to eq(packet_a.id)

    # B is answered first, with a successful grant
    @peer.write(suback(packet_b.id, [0]))
    expect(b.join(5)).to eq(b)
    expect(results[:b].map(&:topic)).to eq(['ops'])
    expect(results[:b].map(&:qos)).to eq([0])

    # Then A is answered with a rejection and a granted QoS 1
    @peer.write(suback(packet_a.id, [0x80, 1]))
    expect(a.join(5)).to eq(a)

    expect(results[:a].map(&:topic)).to eq(['west', 'east'])
    expect(results[:a].map(&:qos)).to eq([nil, 1])
    expect(results[:a].map(&:reason)).to eq(['rejected by broker', nil])
  end

  it "reports a return code count mismatch and leaves nothing half done" do
    connect

    request = Thread.new do
      begin
        @client.subscribe_and_wait('west' => 0, 'east' => 1)
      rescue MQTT::Client::SubscriptionException => e
        e
      end
    end
    packet = @peer.next_packet
    @peer.write(suback(packet.id, [0]))

    expect(request.join(5)).to eq(request)
    error = request.value
    expect(error).to be_a(MQTT::Client::SubscriptionException)
    expect(error.packet_id).to eq(packet.id)
    expect(error.topics).to eq([['west', 0], ['east', 1]])
    expect(error.return_codes).to eq([0])
    expect(error.message).to match(/#{packet.id}/)

    # A plain subscribe and a QoS 1 publish still work afterwards
    @client.subscribe('later')
    plain = @peer.next_packet
    expect(plain.topics).to eq([['later', 0]])

    publish = Thread.new { @client.publish('topic', 'payload', false, 1) }
    pub = @peer.next_packet
    @peer.write(MQTT::Packet::Puback.new(:id => pub.id))
    expect(publish.join(5)).to eq(publish)
    expect(publish.value).to be_truthy
  end

  it "does not give a late answer to a different waiter" do
    connect
    @client.ack_timeout = 0.4

    stale = Thread.new do
      begin
        @client.subscribe_and_wait('stale')
      rescue MQTT::Client::SubscriptionException => e
        e
      end
    end
    stale_packet = @peer.next_packet
    expect(stale.join(5)).to eq(stale)
    expect(stale.value.message).to match(/Timed out/)

    # Force the next request to reuse the identifier of the abandoned one
    @client.instance_variable_set('@last_packet_id', 0xffff)

    fresh = Thread.new { @client.subscribe_and_wait('fresh') }
    fresh_packet = @peer.next_packet
    expect(fresh_packet.id).to eq(stale_packet.id)

    # The stale answer must not complete the fresh request
    @peer.write(suback(stale_packet.id, [0x80]))
    sleep 0.1
    expect(fresh).to be_alive

    # Its own answer does
    @peer.write(suback(fresh_packet.id, [1]))
    expect(fresh.join(5)).to eq(fresh)
    expect(fresh.value.map(&:qos)).to eq([1])
  end

  it "cleans up when the subscription packet cannot be sent" do
    connect
    @client.disconnect(false)

    expect {
      @client.subscribe_and_wait('a/b')
    }.to raise_error(MQTT::NotConnectedException)

    expect(@client.instance_variable_get('@pending_acks')).to be_empty
    expect(@client.instance_variable_get('@forgotten_acks')).to be_empty
  end

  it "cleans up and reports the connection ending while waiting" do
    connect

    waiting = Thread.new do
      begin
        @client.subscribe_and_wait('a/b')
      rescue MQTT::Client::SubscriptionException => e
        e
      end
    end
    @peer.next_packet
    @peer.abort_connection

    expect(waiting.join(5)).to eq(waiting)
    expect(waiting.value).to be_a(MQTT::Client::SubscriptionException)
    expect(waiting.value.message).to match(/Connection closed/)
    expect(@client.instance_variable_get('@pending_acks')).to be_empty
  end

  it "keeps a plain subscribe working alongside a waiting one" do
    connect

    waiting = Thread.new { @client.subscribe_and_wait('first') }
    first = @peer.next_packet

    @client.subscribe('second')
    second = @peer.next_packet
    expect(second.topics).to eq([['second', 0]])

    @peer.write(suback(second.id, [0]))
    @peer.write(suback(first.id, [1]))
    expect(waiting.join(5)).to eq(waiting)
    expect(waiting.value.map(&:qos)).to eq([1])
  end
end
