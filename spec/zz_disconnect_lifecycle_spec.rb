# encoding: BINARY
#
# Integration tests for the disconnect/teardown lifecycle.
#
# They use a real local TCP broker plus a controllable, blockable transport
# so that each race described in the disconnect contract can be reproduced
# deterministically:
#   * a DISCONNECT write that raises
#   * a stale read thread parked in its tail clean-up across a reconnect
#   * QoS 1 publishers waiting for acknowledgements
#

$:.unshift(File.dirname(__FILE__))

require 'spec_helper'
require 'mqtt'
require 'socket'
require 'thread'

# A transport wrapping a real socket whose write failures and read-thread
# clean-up can be controlled by the tests.
class BlockableTransport
  attr_reader :close_count, :written, :read_count

  def initialize(io)
    @io = io
    @mutex = Mutex.new
    @condition = ConditionVariable.new
    @close_count = 0
    @fail_next_write = false
    @written = ''.b
    @post_read_gate = nil
    @parked = false
    @read_count = 0
  end

  def fail_next_write!
    @fail_next_write = true
  end

  def getbyte
    @io.getbyte
  end

  def read(length)
    data = @io.read(length)
    @mutex.synchronize do
      if @post_read_gate
        # One-shot gate: park this read's caller, leaving later reads free.
        @post_read_gate = false
        @parked = true
        @condition.wait(@mutex) until @post_read_gate.nil?
        @parked = false
      end
      @read_count += 1
    end
    data
  end

  def write(data)
    @written << data.b
    raise IOError, 'simulated DISCONNECT write failure' if @fail_next_write

    @io.write(data)
  end

  def closed?
    @mutex.synchronize { @close_count.positive? }
  end

  def close
    @mutex.synchronize do
      @close_count += 1
      @io.close
    end
  end

  def park_after_read!
    @mutex.synchronize { @post_read_gate = true }
  end

  def parked?
    @mutex.synchronize { @parked }
  end

  def release!
    @mutex.synchronize do
      @post_read_gate = nil
      @condition.broadcast
    end
  end

  def to_io
    @io
  end
end

# Client that substitutes controllable transports for its raw TCP sockets.
class LifecycleClient < MQTT::Client
  attr_reader :transports

  def initialize(*args)
    super
    @transports = []
  end

  def last_transport
    @transports.last
  end

  private

  def open_tcp_socket
    io = super
    transport = BlockableTransport.new(io)
    @transports << transport
    transport
  end
end

# Minimal in-process broker; PUBACK replies can be switched off so that a
# QoS 1 publish deterministically remains unacknowledged.
class LifecycleBroker
  attr_reader :packets

  def initialize
    @server = TCPServer.new('127.0.0.1', 0)
    @port = @server.addr[1]
    @packets = []
    @mutex = Mutex.new
    @connections = Queue.new
    @send_pubacks = true
    @thread = Thread.new do
      Thread.current.report_on_exception = false
      loop do
        begin
          client = @server.accept
        rescue IOError
          break
        end
        @connections << client
        Thread.new(client) do |sock|
          Thread.current.report_on_exception = false
          handle(sock)
        end
      end
    end
  end

  attr_accessor :send_pubacks

  def port
    @port
  end

  def next_connection(timeout = 3)
    deadline = Time.now + timeout
    loop do
      begin
        return @connections.pop(true)
      rescue ThreadError
        raise 'timed out waiting for broker connection' if Time.now > deadline

        sleep 0.02
      end
    end
  end

  def stop
    @server.close
    @thread.join(2)
  end

  private

  def handle(sock)
    loop do
      packet = MQTT::Packet.read(sock)
      @mutex.synchronize { @packets << packet }
      case packet
      when MQTT::Packet::Connect
        sock.write(MQTT::Packet::Connack.new(:return_code => 0))
      when MQTT::Packet::Publish
        sock.write(packet)
        sock.write(MQTT::Packet::Puback.new(:id => packet.id)) if packet.qos > 0 && @send_pubacks
      when MQTT::Packet::Pingreq
        sock.write(MQTT::Packet::Pingresp.new)
      when MQTT::Packet::Disconnect
        sock.close
        break
      end
    end
  rescue StandardError
    begin
      sock.close
    rescue StandardError
      nil
    end
  end
end

RSpec.describe 'MQTT::Client disconnect lifecycle' do
  DISCONNECT = "\xE0\x00".b

  def wait_for(seconds = 3)
    deadline = Time.now + seconds
    loop do
      result = yield
      return result if result
      raise 'timed out waiting for condition' if Time.now > deadline

      sleep 0.02
    end
  end

  def wait_blocked(thread, seconds = 3)
    deadline = Time.now + seconds
    loop do
      return if thread.status == 'sleep'
      raise 'thread never became blocked' if thread.status == false || Time.now > deadline

      sleep 0.02
    end
  end

  before(:each) do
    @broker = LifecycleBroker.new
    @client = LifecycleClient.new('127.0.0.1', @broker.port,
                                  :keep_alive => 0, :ack_timeout => 10)
  end

  after(:each) do
    @client.disconnect(false) rescue nil
    @broker.stop
  end

  it 'reports the DISCONNECT write error, finishes clean-up and keeps a reconnect healthy' do
    @broker.send_pubacks = false
    @client.connect
    gen1_conn = @broker.next_connection

    # A QoS 1 publish waiting for its acknowledgement
    waiter = Thread.new { @client.publish('a/b', 'hi', false, 1) }
    wait_blocked(waiter)
    expect(waiter).to be_alive
    expect(@client.instance_variable_get(:@pubacks).size).to eq(1)

    old_transport = @client.last_transport
    expect(old_transport.close_count).to eq(0)

    # The stale read thread holds a freshly-read message and parks in its
    # tail clean-up until released.
    old_transport.park_after_read!
    gen1_conn.write(MQTT::Packet::Publish.new(:topic => 'park', :payload => 'hold'))
    wait_for { old_transport.parked? }
    old_read_thread = @client.instance_variable_get(:@read_thread)
    expect(old_read_thread).to be_alive

    # The DISCONNECT write on the old socket fails
    old_transport.fail_next_write!

    disconnect_error = nil
    disconnect_thread = Thread.new do
      begin
        @client.disconnect
      rescue IOError => e
        disconnect_error = e
      end
    end

    # The caller sees the genuine primary error
    wait_for { !disconnect_error.nil? }
    expect(disconnect_error.message).to match(/simulated DISCONNECT write failure/)

    # The original waiter is released promptly with the disconnected result
    expect(waiter.value).to eq(-1)

    # The old socket is closed exactly once
    wait_for { old_transport.close_count == 1 }
    expect(old_transport.close_count).to eq(1)
    expect(old_transport).to be_closed

    # A new generation can be established while the old read thread is parked
    @client.connect
    gen2_conn = @broker.next_connection
    new_transport = @client.last_transport
    expect(new_transport).not_to equal(old_transport)
    expect(@client).to be_connected

    # The new socket, read loop and publish acknowledgements keep working
    @broker.send_pubacks = true
    expect(@client.publish('c/d', 'bye', false, 1)).to be_truthy

    # Releasing the stale thread does not disturb the new generation
    old_transport.release!
    wait_for { !old_read_thread.alive? }
    expect(@client).to be_connected
    expect(new_transport.close_count).to eq(0)

    # Only the single (failed) DISCONNECT was written, on the old socket
    expect(old_transport.written.scan(DISCONNECT).size).to eq(1)
    expect(new_transport.written.scan(DISCONNECT).size).to eq(0)
    expect(gen2_conn).not_to equal(gen1_conn)

    final = Thread.new { @client.disconnect }
    wait_for { new_transport.close_count == 1 }
    final.join(2)
  end

  it 'does not notify the same waiters twice on repeated disconnects' do
    @broker.send_pubacks = false
    @client.connect
    waiter = Thread.new { @client.publish('a/b', 'x', false, 1) }
    wait_blocked(waiter)
    expect(@client.instance_variable_get(:@pubacks).size).to eq(1)
    transport = @client.last_transport

    transport.fail_next_write!
    errors = []
    threads = 2.times.map do
      Thread.new do
        begin
          @client.disconnect
        rescue IOError => e
          errors << e
        end
      end
    end
    threads.each { |t| t.join(5) }

    expect(errors.size).to eq(1)
    expect(errors.first.message).to match(/simulated DISCONNECT write failure/)
    expect(waiter.value).to eq(-1)
    expect(transport.close_count).to eq(1)
    expect(@client.instance_variable_get(:@pubacks)).to be_empty
  end

  it 'still supports skipping the DISCONNECT packet' do
    @client.connect
    transport = @client.last_transport
    @client.disconnect(false)
    expect(transport).to be_closed
    expect(@client).not_to be_connected
    expect(transport.written.scan(DISCONNECT).size).to eq(0)
  end

  it 'writes exactly one DISCONNECT in the normal, no-write-error flow' do
    @client.connect
    transport = @client.last_transport
    @client.disconnect
    expect(transport).to be_closed
    expect(@client).not_to be_connected
    expect(transport.written.scan(DISCONNECT).size).to eq(1)

    # A repeated disconnect changes nothing and raises nothing
    @client.disconnect
    expect(transport.written.scan(DISCONNECT).size).to eq(1)
    expect(transport.close_count).to eq(1)
  end

  it 'does not let a close error replace the write error' do
    @client.connect
    transport = @client.last_transport
    transport.fail_next_write!

    expect { @client.disconnect }.to raise_error(IOError, /simulated DISCONNECT write failure/)
    expect(@client).not_to be_connected
    expect(transport).to be_closed
  end

  it 'tears down a generation when the read thread fails and still reconnects' do
    reported = Queue.new
    parent = Thread.new do
      begin
        @client.connect
        transport = @client.last_transport
        read_thread = @client.instance_variable_get(:@read_thread)

        transport.instance_variable_get(:@io).close

        deadline = Time.now + 3
        until !@client.connected? || Time.now > deadline
          begin
            sleep 0.05
          rescue IOError => e
            reported << e
          end
        end
        read_thread.join(3)

        @client.connect
        ok = @client.publish('e/f', 'g', false, 1)
        @client.disconnect
        reported << :reconnected if ok
      rescue IOError => e
        reported << e
        @client.connect
        ok = @client.publish('e/f', 'g', false, 1)
        @client.disconnect
        reported << :reconnected if ok
      end
    end

    error = reported.pop
    expect(error).to be_a(IOError)
    expect(error.message).to match(/closed stream/)
    expect(@client).not_to be_connected
    expect(reported.pop).to eq(:reconnected)
    parent.join
  end
end
