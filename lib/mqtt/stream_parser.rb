# encoding: BINARY

module MQTT
  # Incremental parser for unpacking MQTT packets from a stream of bytes.
  #
  # Unlike MQTT::Packet.read (which blocks on a socket) and
  # MQTT::Packet.parse (which expects exactly one complete packet),
  # a StreamParser accepts arbitrary chunks of bytes, as they arrive
  # from a non-blocking read, and hands back each packet as soon as
  # its frame is complete. Bytes belonging to an incomplete trailing
  # frame are kept in an internal buffer until the rest of the frame
  # is fed in.
  #
  # A chunk may contain any number of complete packets followed by the
  # beginning of the next packet; packets are always returned in the
  # order they appeared on the wire and each packet object is delivered
  # exactly once.
  #
  # Example:
  #   parser = MQTT::StreamParser.new
  #   parser.feed(socket.read_nonblock(1024))
  #   parser.each do |packet|
  #     handle(packet)
  #   end
  #
  # Note that receiving no packets (read returns nil) only means "no
  # complete frame is buffered yet"; it never implies that the remote
  # peer has gone away. Use #finish to explicitly mark the end of the
  # input and #incomplete? to detect a truncated trailing frame.
  class StreamParser
    # Create a new, empty stream parser
    def initialize
      @buffer = String.new(encoding: Encoding::BINARY)
      @ended = false
    end

    # Append a chunk of bytes received from the remote peer.
    #
    # Feeding an empty (zero-length) chunk is allowed and is a no-op.
    # Returns self so calls can be chained.
    def feed(data)
      @buffer << data.to_s.b
      self
    end
    alias << feed

    # Return the next complete packet, or nil if the buffered bytes do
    # not yet contain a full frame. A nil return value means "need more
    # bytes", never "peer disconnected".
    def read
      extract_packet
    end

    # Yield every complete packet currently buffered, in wire order.
    # Returns an Enumerator when no block is given.
    def each
      return enum_for(:each) unless block_given?

      while (packet = read)
        yield packet
      end
      self
    end

    # Explicitly mark the end of the input. Packets that were already
    # delivered stay valid, and any remaining partial frame can be
    # detected with #incomplete?. Feeding more data afterwards is still
    # possible and completes the pending frame losslessly.
    def finish
      @ended = true
      self
    end

    # Has the input been explicitly ended with #finish?
    def ended?
      @ended
    end

    # Are there buffered bytes that do not form a complete packet yet?
    def incomplete?
      !@buffer.empty?
    end

    # The number of bytes currently held back because the frames they
    # belong to have not been delivered yet
    def buffered_bytesize
      @buffer.bytesize
    end

    # True when no undelivered data is being held
    def empty?
      @buffer.empty?
    end

    # Discard all buffered state so the parser can be reused for
    # another connection
    def reset
      @buffer.clear
      @ended = false
      self
    end

    private

    # Remove and parse one complete frame from the front of the buffer,
    # or return nil (leaving the buffer untouched) if the frame is not
    # complete yet.
    def extract_packet
      # A frame needs at least the fixed header byte and one length byte
      return nil if @buffer.bytesize < 2

      # Decode the variable-length "remaining length" field
      body_length = 0
      multiplier = 1
      pos = 1
      loop do
        # The length field is incomplete: wait for more bytes instead of
        # assuming the peer has gone away
        return nil if @buffer.bytesize <= pos

        digit = @buffer.getbyte(pos)
        body_length += (digit & 0x7F) * multiplier
        multiplier *= 0x80
        pos += 1
        break if (digit & 0x80).zero?
        if pos > 4
          raise ProtocolException, 'Invalid packet: remaining length field is longer than 4 bytes'
        end
      end

      frame_length = pos + body_length
      # The body has not fully arrived yet
      return nil if @buffer.bytesize < frame_length

      # Slice the frame out of the buffer, so that only bytes belonging
      # to undelivered frames are retained and each packet is built
      # from its own private copy of the data
      MQTT::Packet.parse(@buffer.slice!(0...frame_length))
    end
  end
end
