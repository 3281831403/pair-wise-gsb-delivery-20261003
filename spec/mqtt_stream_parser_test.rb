# encoding: BINARY
# Encoding is set to binary, so that the binary packets aren't validated as UTF-8

$:.unshift(File.join(File.dirname(__FILE__), '..', 'lib'))

require 'mqtt'
require 'stringio'
require 'minitest/autorun'

describe MQTT::StreamParser do
  # A PUBLISH with a body bigger than 127 bytes, so that its remaining
  # length field needs two bytes on the wire
  let(:big_payload) { 'x' * 300 }
  let(:publish1) { MQTT::Packet::Publish.new(:topic => 'a/b', :payload => 'hello') }
  let(:publish2) { MQTT::Packet::Publish.new(:topic => 'test/long', :payload => big_payload) }
  let(:bytes1) { publish1.to_s }
  let(:bytes2) { publish2.to_s }
  let(:pingreq_bytes) { MQTT::Packet::Pingreq.new.to_s }

  it 'delivers frames in order across chunk boundaries and keeps the incomplete tail' do
    parser = MQTT::StreamParser.new

    # Chunk 1: one complete PUBLISH, then the fixed header byte of the
    # next PUBLISH plus only the first byte of its two-byte length field
    chunk1 = bytes1 + bytes2[0..1]
    parser.feed(chunk1)

    first = parser.read
    _(first).must_be_instance_of MQTT::Packet::Publish
    _(first.topic).must_equal 'a/b'
    _(first.payload).must_equal 'hello'
    first_flags = first.flags.dup
    _(parser.read).must_be_nil
    # Only the undelivered partial frame (header byte + length byte) is retained
    _(parser.buffered_bytesize).must_equal 2
    _(parser.incomplete?).must_equal true

    # Chunk 2: completes only the multi-byte remaining-length field
    parser.feed(bytes2[2..2])
    _(parser.read).must_be_nil
    _(parser.buffered_bytesize).must_equal 3

    # Chunk 3: completes the payload and appends a very short frame (PINGREQ)
    parser.feed(bytes2[3..-1] + pingreq_bytes)

    second = parser.read
    _(second).must_be_instance_of MQTT::Packet::Publish
    _(second.topic).must_equal 'test/long'
    _(second.payload).must_equal big_payload

    third = parser.read
    _(third).must_be_instance_of MQTT::Packet::Pingreq
    _(parser.read).must_be_nil
    _(parser.buffered_bytesize).must_equal 0
    _(parser.empty?).must_equal true

    # The packet delivered first must not be affected by later feeds
    _(first.topic).must_equal 'a/b'
    _(first.payload).must_equal 'hello'
    _(first.flags).must_equal first_flags
  end

  it 'never mistakes a temporary lack of bytes for a disconnect' do
    parser = MQTT::StreamParser.new
    parser.feed(bytes1[0..2])
    _(parser.read).must_be_nil
    _(parser.ended?).must_equal false
    # Feeding the rest later completes the frame losslessly
    parser.feed(bytes1[3..-1])
    packet = parser.read
    _(packet).must_be_instance_of MQTT::Packet::Publish
    _(packet.payload).must_equal 'hello'
  end

  it 'distinguishes an incomplete trailing frame after the input ends, and can still resume' do
    parser = MQTT::StreamParser.new
    split = bytes1.bytesize / 2
    parser.feed(pingreq_bytes + bytes1[0...split])

    delivered = parser.each.to_a
    _(delivered.length).must_equal 1
    _(delivered.first).must_be_instance_of MQTT::Packet::Pingreq

    parser.finish
    _(parser.ended?).must_equal true
    # The half packet is distinguishable as incomplete, not an error
    _(parser.incomplete?).must_equal true
    _(parser.buffered_bytesize).must_equal split
    _(parser.read).must_be_nil
    # Already delivered frames remain valid
    _(delivered.first.type_id).must_equal 12

    # Continuing to read completes the pending frame losslessly
    parser.feed(bytes1[split..-1])
    packet = parser.read
    _(packet).must_be_instance_of MQTT::Packet::Publish
    _(packet.topic).must_equal 'a/b'
    _(packet.payload).must_equal 'hello'
    _(parser.incomplete?).must_equal false
  end

  it 'treats zero-byte chunks as a no-op' do
    parser = MQTT::StreamParser.new
    parser.feed(bytes1[0..2])
    parser.feed('')
    parser.feed('')
    _(parser.buffered_bytesize).must_equal 3
    _(parser.read).must_be_nil
    parser.feed(bytes1[3..-1])
    _(parser.read).must_be_instance_of MQTT::Packet::Publish
    _(parser.empty?).must_equal true
  end

  it 'can be reset and reused for the next connection' do
    parser = MQTT::StreamParser.new
    parser.feed(bytes1[0..3])
    parser.reset
    _(parser.empty?).must_equal true
    _(parser.ended?).must_equal false
    _(parser.buffered_bytesize).must_equal 0

    connack = MQTT::Packet::Connack.new(:return_code => 0).to_s
    pingresp = MQTT::Packet::Pingresp.new.to_s
    parser.feed(connack + pingresp)
    packets = parser.each.to_a
    _(packets.map(&:class)).must_equal [MQTT::Packet::Connack, MQTT::Packet::Pingresp]
    _(packets.first.return_code).must_equal 0
  end

  it 'handles a large payload arriving in many small chunks without duplicates' do
    payload = (0...100_000).map { |i| (i % 256).chr }.join
    publish = MQTT::Packet::Publish.new(:topic => 'big', :payload => payload)
    bytes = publish.to_s

    parser = MQTT::StreamParser.new
    received = []
    bytes.scan(/.{1,997}/m).each do |slice|
      parser.feed(slice)
      parser.each { |packet| received << packet }
    end

    _(received.length).must_equal 1
    _(received.first.topic).must_equal 'big'
    _(received.first.payload).must_equal payload
    _(parser.empty?).must_equal true
  end

  it 'delivers each frame exactly once when many frames are fed in small pieces' do
    stream = pingreq_bytes * 50
    parser = MQTT::StreamParser.new
    received = []
    stream.bytes.each_slice(7) do |slice|
      parser.feed(slice.pack('C*'))
      parser.each { |packet| received << packet }
    end
    _(received.length).must_equal 50
    _(received.map(&:object_id).uniq.length).must_equal 50
    _(received.all? { |p| p.is_a?(MQTT::Packet::Pingreq) }).must_equal true
  end

  it 'only retains bytes of undelivered frames in its buffer' do
    parser = MQTT::StreamParser.new
    parser.feed(bytes1 + bytes1 + bytes1[0..1])
    _(parser.read).must_be_instance_of MQTT::Packet::Publish
    _(parser.buffered_bytesize).must_equal bytes1.bytesize + 2
    _(parser.read).must_be_instance_of MQTT::Packet::Publish
    _(parser.buffered_bytesize).must_equal 2
    parser.feed(bytes1[2..-1])
    _(parser.read).must_be_instance_of MQTT::Packet::Publish
    _(parser.buffered_bytesize).must_equal 0
  end

  it 'raises a protocol error for a malformed remaining length field' do
    parser = MQTT::StreamParser.new
    parser.feed("\x30\xFF\xFF\xFF\xFF\x7F".b)
    _(proc { parser.read }).must_raise MQTT::ProtocolException
  end

  it 'raises a protocol error for an invalid packet type' do
    parser = MQTT::StreamParser.new
    parser.feed("\x00\x00".b)
    _(proc { parser.read }).must_raise MQTT::ProtocolException
  end
end

describe 'existing single-packet and blocking contracts' do
  it 'still parses a single packet with MQTT::Packet.parse' do
    packet = MQTT::Packet.parse(MQTT::Packet::Publish.new(:topic => 'a/b', :payload => 'hello').to_s)
    _(packet).must_be_instance_of MQTT::Packet::Publish
    _(packet.topic).must_equal 'a/b'
    _(packet.payload).must_equal 'hello'
  end

  it 'still reads a packet from a blocking socket with MQTT::Packet.read' do
    bytes = MQTT::Packet::Publish.new(:topic => 'a/b', :payload => 'hello').to_s
    packet = MQTT::Packet.read(StringIO.new(bytes))
    _(packet).must_be_instance_of MQTT::Packet::Publish
    _(packet.topic).must_equal 'a/b'
    _(packet.payload).must_equal 'hello'
  end

  it 'still raises when reading from a closed socket with MQTT::Packet.read' do
    io = StringIO.new('')
    _(proc { MQTT::Packet.read(io) }).must_raise MQTT::ProtocolException
  end
end
