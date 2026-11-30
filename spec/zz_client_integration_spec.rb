$:.unshift(File.dirname(__FILE__))

require 'spec_helper'
require 'mqtt'
require 'fake_server'

describe "a client talking to a server" do

  before(:each) do
    @error_log = StringIO.new
    @server = MQTT::FakeServer.new
    @server.just_one_connection = true
    @server.respond_to_pings = true
    @server.logger = Logger.new(@error_log)
    @server.logger.level = Logger::WARN
    @server.start

    @client = MQTT::Client.new(@server.address, @server.port)
  end

  after(:each) do
    @client.disconnect
    @server.stop
  end

  context "connecting and publishing a packet" do
    def connect_and_publish(options = {})
      @client.connect

      retain = options.fetch(:retain) { false }
      qos = options.fetch(:qos) { 0 }

      @client.publish('test', 'foobar', retain, qos)
      @client.disconnect
      @server.thread.join(1)
    end

    it "the server should have received a packet" do
      connect_and_publish
      expect(@server.last_publish).not_to be_nil
    end

    it "the server should have received the correct topic" do
      connect_and_publish
      expect(@server.last_publish.topic).to eq('test')
    end

    it "the server should have received the correct payload" do
      connect_and_publish
      expect(@server.last_publish.payload).to eq('foobar')
    end

    it "the server should not report any errors" do
      connect_and_publish
      expect(@error_log.string).to be_empty
    end

    context "with qos > 0" do
      it "the server should have received a packet without timeout" do
        connect_and_publish(:qos => 1)
        expect(@server.last_publish).not_to be_nil
      end
    end
  end

  context "connecting, subscribing to a topic and getting a message" do
    def connect_and_subscribe
      @client.connect
      @client.subscribe('test')
      @topic, @message = @client.get
      @client.disconnect
    end

    it "the client should have received the right topic name" do
      connect_and_subscribe
      expect(@topic).to eq('test')
    end

    it "the client should have received the right message" do
      connect_and_subscribe
      expect(@message).to eq('hello test')
    end

    it "the server should not report any errors" do
      connect_and_subscribe
      expect(@error_log.string).to be_empty
    end
  end

  context "connecting, subscribing to a topic and getting a packet" do
    def connect_and_subscribe
      @client.connect
      @client.subscribe('test', 'foobar')
      @packet = @client.get_packet
      @client.disconnect
    end

    it "the client should have received a packet" do
      connect_and_subscribe
      expect(@packet).not_to be_nil
    end

    it "the client should have received the correct topic" do
      connect_and_subscribe
      expect(@packet.topic).to eq('test')
    end

    it "the client should have received the correct payload" do
      connect_and_subscribe
      expect(@packet.payload).to eq('hello test')
    end

    it "the client should have received a retained packet" do
      connect_and_subscribe
      expect(@packet.retain).to be_truthy
    end

    it "the server should not report any errors" do
      connect_and_subscribe
      expect(@error_log.string).to be_empty
    end
  end

  context "sends pings when idle" do
    def connect_and_ping(keep_alive)
      @client.keep_alive = keep_alive
      @client.connect
      @server.thread.join(2)
      @client.disconnect
    end

    context "when keep-alive=1" do
      it "the server should have received at least one ping" do
        connect_and_ping(1)
        expect(@server.pings_received).to be >= 1
      end

      it "the server should not report any errors" do
        connect_and_ping(1)
        expect(@error_log.string).to be_empty
      end
    end

    context "when keep-alive=0" do
      it "the server should not receive any pings" do
        connect_and_ping(0)
        expect(@server.pings_received).to eq(0)
      end

      it "the server should not report any errors" do
        connect_and_ping(0)
        expect(@error_log.string).to be_empty
      end
    end
  end

  context "detects server not sending ping responses" do
    def connect_and_timeout(keep_alive)
      @server.respond_to_pings = false
      @client.keep_alive = keep_alive
      @client.connect
      # The response deadline is anchored to the time the PINGREQ is sent
      # (up to one keep-alive interval after connecting), so wait long
      # enough for the ping to be sent and its deadline to pass
      sleep(keep_alive * 5)
    end

    context "when keep-alive=1" do
      it "the server should have received at least one ping" do
        expect {
          connect_and_timeout(1)
        }.to raise_error(
          MQTT::ProtocolException,
          'No Ping Response received for 2 seconds'
        )
      end
    end
  end

  context "keep-alive scheduling over a real socket with a controllable clock" do
    before(:each) do
      # Fake monotonic clock: time only advances when the test says so
      @now = 0.0
      @client = MQTT::Client.new(@server.address, @server.port, :keep_alive => 10)
      allow(@client).to receive(:current_time) { @now }
    end

    # Wait (in real time) until the read loop and server have reacted
    def wait_for
      Timeout.timeout(5) do
        sleep 0.02 until yield
      end
    end

    it "sends a single PINGREQ and raises in the connecting thread when no response arrives" do
      @server.respond_to_pings = false
      @client.connect

      # t=10: the read loop writes the first PINGREQ
      @now = 10.0
      wait_for { @server.pings_received == 1 }

      # t=18: a business packet is written, still no PINGRESP
      @now = 18.0
      @client.publish('a/b', 'payload')

      # t=26: the read loop wakes up late; the first round (deadline t=25)
      # is reported as timed out in the thread that called connect
      @now = 26.0
      expect {
        wait_for { !@client.connected? }
        sleep 0.5
      }.to raise_error(
        MQTT::ProtocolException,
        'No Ping Response received for 15 seconds'
      )

      # Only one heartbeat frame was ever sent
      expect(@server.pings_received).to eq(1)
    end

    it "schedules the next round normally when responses arrive" do
      @client.connect

      # t=10: first PINGREQ, the server responds immediately
      @now = 10.0
      wait_for { @server.pings_received == 1 }

      # t=20: the next round is sent one keep-alive interval later
      @now = 20.0
      wait_for { @server.pings_received == 2 }

      # t=30: and the round after that
      @now = 30.0
      wait_for { @server.pings_received == 3 }

      expect(@client.connected?).to be_truthy
    end

    it "starts a fresh keep-alive round after reconnecting" do
      @server.just_one_connection = false
      @server.respond_to_pings = false
      @client.connect

      # The first connection's round times out without a response
      @now = 10.0
      wait_for { @server.pings_received == 1 }
      @now = 26.0
      expect {
        wait_for { !@client.connected? }
        sleep 0.5
      }.to raise_error(MQTT::ProtocolException)

      # Reconnect: the old read loop's responses and timers must not
      # affect the new connection's heartbeat state
      @server.respond_to_pings = true
      @now = 100.0
      @client.connect
      expect(@client.connected?).to be_truthy

      # No stale timeout and no immediate ping on the new connection
      # (pings_received is reset by the server for each connection)
      @now = 109.9
      sleep 1.2
      expect(@server.pings_received).to eq(0)
      expect(@client.connected?).to be_truthy

      # The next round is sent on the new connection's own schedule
      @now = 110.0
      wait_for { @server.pings_received == 1 }
      @now = 120.0
      wait_for { @server.pings_received == 2 }
      expect(@client.connected?).to be_truthy
    end
  end

end
