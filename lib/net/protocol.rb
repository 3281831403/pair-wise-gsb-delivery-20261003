# frozen_string_literal: true
#
# = net/protocol.rb
#
#--
# Copyright (c) 1999-2004 Yukihiro Matsumoto
# Copyright (c) 1999-2004 Minero Aoki
#
# written and maintained by Minero Aoki <aamine@loveruby.net>
#
# This program is free software. You can re-distribute and/or
# modify this program under the same terms as Ruby itself,
# Ruby Distribute License or GNU General Public License.
#
# $Id$
#++
#
# WARNING: This file is going to remove.
# Do not rely on the implementation written in this file.
#

require 'socket'
require 'timeout'
require 'io/wait' if RUBY_VERSION < '3.2'

module Net # :nodoc:

  class Protocol   #:nodoc: internal use only
    VERSION = "0.4.0"

    private
    def Protocol.protocol_param(name, val)
      module_eval(<<-End, __FILE__, __LINE__ + 1)
        def #{name}
          #{val}
        end
      End
    end

    def ssl_socket_connect(s, timeout)
      if timeout
        while true
          raise Net::OpenTimeout if timeout <= 0
          start = Process.clock_gettime Process::CLOCK_MONOTONIC
          # to_io is required because SSLSocket doesn't have wait_readable yet
          case s.connect_nonblock(exception: false)
          when :wait_readable; s.to_io.wait_readable(timeout)
          when :wait_writable; s.to_io.wait_writable(timeout)
          else; break
          end
          timeout -= Process.clock_gettime(Process::CLOCK_MONOTONIC) - start
        end
      else
        s.connect
      end
    end

    tcp_socket_parameters = TCPSocket.instance_method(:initialize).parameters
    TCP_SOCKET_NEW_HAS_OPEN_TIMEOUT = if tcp_socket_parameters != [[:rest]]
      tcp_socket_parameters.include?([:key, :open_timeout])
    else
      # Use Socket.tcp to find out since there is no parameters information for TCPSocket#initialize
      # See discussion in https://github.com/ruby/net-http/pull/224
      Socket.method(:tcp).parameters.include?([:key, :open_timeout])
    end
    private_constant :TCP_SOCKET_NEW_HAS_OPEN_TIMEOUT
  end


  # :stopdoc:
  class ProtocolError          < StandardError; end
  class ProtoSyntaxError       < ProtocolError; end
  class ProtoFatalError        < ProtocolError; end
  class ProtoUnknownError      < ProtocolError; end
  class ProtoServerError       < ProtocolError; end
  class ProtoAuthError         < ProtocolError; end
  class ProtoCommandError      < ProtocolError; end
  class ProtoRetriableError    < ProtocolError; end
  ProtocRetryError = ProtoRetriableError
  # :startdoc:

  ##
  # ReadLimitExceeded, a subclass of ProtocolError, is raised if the
  # terminator is not found within the byte limit given to
  # Net::BufferedIO#readuntil.
  #
  # The limit is the largest result readuntil may return, counting the
  # terminator itself, so a limit of 4 accepts "abc\n" and rejects
  # "abcd\n". Unlike the limit of IO#gets it never truncates a result to
  # fit. Either the whole thing comes back or this is raised, except
  # under ignore_eof, which still returns what was buffered when the
  # stream ended. The count is in bytes while the IO hands back binary
  # strings, which every real one does.
  #
  # It bounds one call, not a connection. The unconsumed buffer can
  # still run one BUFSIZE past the limit, and a peer sending endless
  # short lines is not bounded at all.
  #
  # Nothing is consumed when this is raised, so the usual response is to
  # close the connection rather than read on under a wider limit.

  class ReadLimitExceeded < ProtocolError; end

  ##
  # OpenTimeout, a subclass of Timeout::Error, is raised if a connection cannot
  # be created within the open_timeout.

  class OpenTimeout            < Timeout::Error; end

  ##
  # ReadTimeout, a subclass of Timeout::Error, is raised if a chunk of the
  # response cannot be read within the read_timeout.

  class ReadTimeout < Timeout::Error
    # :stopdoc:
    def initialize(io = nil)
      @io = io
    end
    attr_reader :io

    def message
      msg = super
      if @io
        msg = "#{msg} with #{@io.inspect}"
      end
      msg
    end
  end

  ##
  # WriteTimeout, a subclass of Timeout::Error, is raised if a chunk of the
  # response cannot be written within the write_timeout.  Not raised on Windows.

  class WriteTimeout < Timeout::Error
    # :stopdoc:
    def initialize(io = nil)
      @io = io
    end
    attr_reader :io

    def message
      msg = super
      if @io
        msg = "#{msg} with #{@io.inspect}"
      end
      msg
    end
  end

  # Raised by Net::BufferedIO#read_credential when a receiver that can
  # confirm itself stops a read before every offered byte was committed.
  # The receiver's own failure, if any, is kept as #cause. The
  # credential's receipt still states exactly how far the receiver got,
  # and the uncommitted bytes stay in the read buffer for a later read.
  class ReadAborted < ProtocolError
    def initialize(message, credential)
      super(message)
      @credential = credential
    end

    attr_reader :credential
  end


  # Handed to a receiver that understands byte-by-byte confirmation.
  # The receiver commits the bytes it has durably taken over with
  # #commit; only committed bytes are ever advanced past on a retry.
  class ReadAcknowledgment   #:nodoc: internal use only
    def initialize(chunk_bytesize)
      @chunk_bytesize = chunk_bytesize
      @committed = 0
    end

    # The number of bytes the receiver has committed, never exceeding
    # the size of the chunk being acknowledged.
    attr_reader :committed

    # Marks +bytes+ bytes of the current chunk as durably received.
    # Counts are cumulative within one chunk, so a streaming receiver
    # can commit as it goes. Returns the acknowledgment itself.
    def commit(bytes)
      bytes = Integer(bytes)
      if bytes < @committed || bytes > @chunk_bytesize
        raise ArgumentError,
              "cannot commit #{bytes} bytes for a #{@chunk_bytesize} byte chunk (already committed #{@committed})"
      end
      @committed = bytes
      self
    end
  end


  # The outcome of a credentialed read. #committed_bytes is the exact
  # position, relative to the start of the read, that is safe to resume
  # after. It is nil when the receiver cannot confirm itself, because in
  # that case the real position is unknowable.
  class ReadReceipt   #:nodoc: internal use only
    # One attempt to hand bytes over. +sequence+ is connection-wide and
    # monotonic, so it pinpoints exactly which delivery reached the
    # receiver, including after a retry.
    Delivery = Struct.new(:sequence, :bytes, :error, keyword_init: true)

    def initialize
      @deliveries = []
      @unknown = false
      @short = false
    end

    attr_reader :deliveries

    # :committed:: every offered byte was durably taken over
    # :partial::   some bytes were confirmed, the rest were retained
    # :unknown::   the receiver cannot confirm itself, so nothing is
    #              guaranteed even if bytes were written
    def status
      if @unknown
        :unknown
      elsif @short
        :partial
      else
        :committed
      end
    end

    def committed_bytes
      return nil if @unknown
      @committed_bytes ||= 0
    end

    def record_delivery(sequence, bytes, error)
      @deliveries << Delivery.new(sequence: sequence, bytes: bytes, error: error)
    end

    def mark_unknown
      @unknown = true
    end

    def mark_short
      @short = true
    end

    def add_committed(bytes)
      return if @unknown
      @committed_bytes = committed_bytes + bytes
    end
  end


  class BufferedIO   #:nodoc: internal use only
    def initialize(io, read_timeout: 60, write_timeout: 60, continue_timeout: nil, debug_output: nil)
      @io = io
      @read_timeout = read_timeout
      @write_timeout = write_timeout
      @continue_timeout = continue_timeout
      @debug_output = debug_output
      @rbuf = ''.b
      @rbuf_empty = true
      @rbuf_offset = 0
    end

    attr_reader :io
    attr_accessor :read_timeout
    attr_accessor :write_timeout
    attr_accessor :continue_timeout
    attr_accessor :debug_output

    def inspect
      "#<#{self.class} io=#{@io}>"
    end

    def eof?
      @io.eof?
    end

    def closed?
      @io.closed?
    end

    def close
      @io.close
    end

    #
    # Read
    #

    public

    def read(len, dest = ''.b, ignore_eof = false)
      raise ArgumentError, "negative length #{len} given" if len < 0
      LOG "reading #{len} bytes..."
      read_bytes = 0
      begin
        while read_bytes + rbuf_size < len
          if s = rbuf_consume_all
            read_bytes += s.bytesize
            dest << s
          end
          rbuf_fill
        end
        s = rbuf_consume(len - read_bytes)
        read_bytes += s.bytesize
        dest << s
      rescue EOFError
        raise unless ignore_eof
      end
      LOG "read #{read_bytes} bytes"
      dest
    end

    # A resumable, confirmable read.
    #
    # Unlike #read, which only offers the old all-or-nothing contract,
    # this hands the caller a Net::ReadCredential whose receipt says
    # exactly how far a receiver has durately committed. A receiver that
    # responds to #receive(chunk, acknowledgment) can confirm bytes one
    # by one through the acknowledgment; when its write fails, the
    # uncommitted tail is kept in the read buffer instead of being
    # dropped, so a later read continues at the true position without
    # replaying anything already delivered. A receiver that only knows
    # #<< keeps working, but its failure is reported as :unknown.
    #
    # Call #cancel on the credential to abandon an unfinished read; the
    # buffered bytes it never used stay available to an ordinary #read.
    def read_credential(len, dest, ignore_eof = false)
      raise ArgumentError, "negative length #{len} given" if len < 0
      credential = ReadCredential.new
      run_credential_read(credential, len, dest, ignore_eof)
      credential
    end

    def read_all(dest = ''.b)
      LOG 'reading all...'
      read_bytes = 0
      begin
        while true
          if s = rbuf_consume_all
            read_bytes += s.bytesize
            dest << s
          end
          rbuf_fill
        end
      rescue EOFError
        ;
      end
      LOG "read #{read_bytes} bytes"
      dest
    end

    def readuntil(terminator, ignore_eof = false, limit: nil)
      unless limit.nil? || (Integer === limit && limit > 0)
        # Integer === calls nothing on limit, and only an Integer is
        # echoed back, so validation never runs the caller's code.
        got = Integer === limit ? limit : "a non-Integer"
        raise ArgumentError, "limit must be a positive Integer, got #{got}"
      end
      offset = @rbuf_offset
      begin
        until idx = @rbuf.index(terminator, offset)
          if limit && rbuf_size > limit
            raise ReadLimitExceeded, "exceeded the #{limit} byte read limit"
          end
          # Rewind so a terminator split across reads is still found. The
          # floor guards two things. String#index reads a negative offset
          # as counting from the end, and an offset below @rbuf_offset
          # matches inside bytes already returned.
          offset = [@rbuf.bytesize - terminator.bytesize + 1, @rbuf_offset].max
          rbuf_fill
        end
        len = idx + terminator.bytesize - @rbuf_offset
        if limit && len > limit
          raise ReadLimitExceeded, "exceeded the #{limit} byte read limit"
        end
        return rbuf_consume(len)
      rescue EOFError
        raise unless ignore_eof
        return rbuf_consume
      end
    end

    def readline
      readuntil("\n").chop
    end

    private

    BUFSIZE = 1024 * 16

    def rbuf_fill
      tmp = @rbuf_empty ? @rbuf : nil
      case rv = @io.read_nonblock(BUFSIZE, tmp, exception: false)
      when String
        @rbuf_empty = false
        if rv.equal?(tmp)
          @rbuf_offset = 0
        else
          @rbuf << rv
          rv.clear
        end
        return
      when :wait_readable
        (io = @io.to_io).wait_readable(@read_timeout) or raise Net::ReadTimeout.new(io)
        # continue looping
      when :wait_writable
        # OpenSSL::Buffering#read_nonblock may fail with IO::WaitWritable.
        # http://www.openssl.org/support/faq.html#PROG10
        (io = @io.to_io).wait_writable(@read_timeout) or raise Net::ReadTimeout.new(io)
        # continue looping
      when nil
        raise EOFError, 'end of file reached'
      end while true
    end

    def rbuf_flush
      if @rbuf_empty
        @rbuf.clear
        @rbuf_offset = 0
      end
      nil
    end

    def rbuf_size
      @rbuf.bytesize - @rbuf_offset
    end

    def rbuf_consume_all
      rbuf_consume if rbuf_size > 0
    end

    def rbuf_consume(len = nil)
      if @rbuf_offset == 0 && (len.nil? || len == @rbuf.bytesize)
        s = @rbuf
        @rbuf = ''.b
        @rbuf_offset = 0
        @rbuf_empty = true
      elsif len.nil?
        s = @rbuf.byteslice(@rbuf_offset..-1)
        @rbuf = ''.b
        @rbuf_offset = 0
        @rbuf_empty = true
      else
        s = @rbuf.byteslice(@rbuf_offset, len)
        @rbuf_offset += len
        @rbuf_empty = @rbuf_offset == @rbuf.bytesize
        rbuf_flush
      end

      @debug_output << %Q[-> #{s.dump}\n] if @debug_output
      s
    end

    # A single resumable read handed out by BufferedIO#read_credential.
    # #receipt records every delivery attempt and the bytes confirmed,
    # while #cancel returns the buffered bytes the read never used.
    class ReadCredential
      def initialize
        @receipt = ReadReceipt.new
        @active = true
      end

      attr_reader :receipt

      def active?
        @active
      end

      def cancelled?
        !@active && @cancelled
      end

      # Abandons an unfinished read. Bytes already fetched into the
      # read buffer but not yet committed are restored by the caller, so
      # a fresh read can start from the data that is actually still
      # available. Returns self.
      def cancel
        @active = false
        @cancelled = true
        self
      end

      def stop
        @active = false
      end
    end

    private

    def next_delivery_sequence
      @delivery_sequence = (@delivery_sequence || 0) + 1
    end

    def run_credential_read(credential, len, dest, ignore_eof)
      read_bytes = 0
      acknowledging = dest.respond_to?(:receive)
      begin
        while read_bytes + rbuf_size < len
          s = rbuf_consume_all
          if s
            read_bytes += deliver_to_receiver(credential, dest, s, acknowledging)
          end
          break unless credential.active?
          rbuf_fill
        end
        if credential.active?
          s = rbuf_consume(len - read_bytes)
          read_bytes += deliver_to_receiver(credential, dest, s, acknowledging)
        end
      rescue EOFError
        raise unless ignore_eof
      end
    end

    # Delivers one chunk and returns how many bytes are safe to count as
    # advanced. On any failure the unconfirmed tail is put back at the
    # front of the read buffer, so the next read resumes exactly there.
    def deliver_to_receiver(credential, dest, chunk, acknowledging)
      return 0 if chunk.empty?
      sequence = next_delivery_sequence
      receipt = credential.receipt

      unless acknowledging
        begin
          dest << chunk
        rescue StandardError => error
          receipt.record_delivery(sequence, chunk.bytesize, error)
          receipt.mark_unknown
          credential.stop
          raise ReadAborted.new(
            "receiver without byte-by-byte confirmation failed; committed position is unknown",
            credential
          ), cause: error
        end
        receipt.record_delivery(sequence, chunk.bytesize, nil)
        receipt.add_committed(chunk.bytesize)
        return chunk.bytesize
      end

      ack = ReadAcknowledgment.new(chunk.bytesize)
      error = nil
      begin
        dest.receive(chunk, ack)
      rescue StandardError => delivery_error
        error = delivery_error
        receipt.record_delivery(sequence, chunk.bytesize, error)
      end
      receipt.record_delivery(sequence, chunk.bytesize, error) unless error

      committed = ack.committed
      receipt.add_committed(committed)
      if committed < chunk.bytesize
        receipt.mark_short
        retain_uncommitted_bytes(chunk.byteslice(committed..-1))
        credential.stop
        if error
          raise ReadAborted.new(
            "receiver committed only #{committed} of #{chunk.bytesize} bytes before failing",
            credential
          ), cause: error
        end
        raise ReadAborted.new(
          "receiver committed only #{committed} of #{chunk.bytesize} bytes",
          credential
        )
      end
      committed
    end

    def retain_uncommitted_bytes(tail)
      return if tail.empty?
      @rbuf = tail + @rbuf.byteslice(@rbuf_offset..-1)
      @rbuf_offset = 0
      @rbuf_empty = false
    end

    #
    # Write
    #

    public

    def write(*strs)
      writing {
        write0(*strs)
      }
    end

    alias << write

    def writeline(str)
      writing {
        write0 str + "\r\n"
      }
    end

    private

    def writing
      @written_bytes = 0
      @debug_output << '<- ' if @debug_output
      yield
      @debug_output << "\n" if @debug_output
      @written_bytes
    ensure
      @written_bytes = nil
    end

    def write0(*strs)
      @debug_output << strs.map(&:dump).join if @debug_output
      orig_written_bytes = @written_bytes
      strs.each_with_index do |str, i|
        need_retry = true
        case len = @io.write_nonblock(str, exception: false)
        when Integer
          @written_bytes += len
          len -= str.bytesize
          if len == 0
            if strs.size == i+1
              return @written_bytes - orig_written_bytes
            else
              need_retry = false
              # next string
            end
          elsif len < 0
            str = str.byteslice(len, -len)
          else # len > 0
            need_retry = false
            # next string
          end
          # continue looping
        when :wait_readable
          (io = @io.to_io).wait_readable(@write_timeout) or raise Net::WriteTimeout.new(io)
          # continue looping
        when :wait_writable
          (io = @io.to_io).wait_writable(@write_timeout) or raise Net::WriteTimeout.new(io)
          # continue looping
        end while need_retry
      end
    end

    #
    # Logging
    #

    private

    def LOG_off
      @save_debug_out = @debug_output
      @debug_output = nil
    end

    def LOG_on
      @debug_output = @save_debug_out
    end

    def LOG(msg)
      return unless @debug_output
      @debug_output << msg + "\n"
    end
  end


  class InternetMessageIO < BufferedIO   #:nodoc: internal use only
    def initialize(*, **)
      super
      @wbuf = nil
    end

    #
    # Read
    #

    def each_message_chunk
      LOG 'reading message...'
      LOG_off()
      begin
        read_bytes = 0
        while (line = readuntil("\r\n")) != ".\r\n"
          read_bytes += line.size
          yield line.delete_prefix('.')
        end
      ensure
        LOG_on()
      end
      LOG "read message (#{read_bytes} bytes)"
    end

    # *library private* (cannot handle 'break')
    def each_list_item
      while (str = readuntil("\r\n")) != ".\r\n"
        yield str.chop
      end
    end

    def write_message_0(src)
      prev = @written_bytes
      each_crlf_line(src) do |line|
        write0 dot_stuff(line)
      end
      @written_bytes - prev
    end

    #
    # Write
    #

    def write_message(src)
      LOG "writing message from #{src.class}"
      LOG_off()
      begin
        len = writing {
          using_each_crlf_line {
            write_message_0 src
          }
        }
      ensure
        LOG_on()
      end
      LOG "wrote #{len} bytes"
      len
    end

    def write_message_by_block(&block)
      LOG 'writing message from block'
      LOG_off()
      begin
        len = writing {
          using_each_crlf_line {
            begin
              block.call(WriteAdapter.new(self.method(:write_message_0)))
            rescue LocalJumpError
              # allow `break' from writer block
            end
          }
        }
      ensure
        LOG_on()
      end
      LOG "wrote #{len} bytes"
      len
    end

    private

    def dot_stuff(s)
      s.sub(/\A\./, '..')
    end

    def using_each_crlf_line
      @wbuf = ''.b
      yield
      if not @wbuf.empty?   # unterminated last line
        write0 dot_stuff(@wbuf.chomp) + "\r\n"
      elsif @written_bytes == 0   # empty src
        write0 "\r\n"
      end
      write0 ".\r\n"
      nil
    ensure
      @wbuf = nil
    end

    def each_crlf_line(src)
      buffer_filling(@wbuf, src) do
        while line = @wbuf.slice!(/\A[^\r\n]*(?:\n|\r(?:\n|(?!\z)))/)
          yield line.chomp("\n") + "\r\n"
        end
      end
    end

    def buffer_filling(buf, src)
      case src
      when String    # for speeding up.
        0.step(src.size - 1, 1024) do |i|
          buf << src[i, 1024]
          yield
        end
      when File    # for speeding up.
        while s = src.read(1024)
          buf << s
          yield
        end
      else    # generic reader
        src.each do |str|
          buf << str
          yield if buf.size > 1024
        end
        yield unless buf.empty?
      end
    end
  end


  #
  # The writer adapter class
  #
  class WriteAdapter
    # :stopdoc:
    def initialize(writer)
      @writer = writer
    end

    def inspect
      "#<#{self.class} writer=#{@writer.inspect}>"
    end

    def write(str)
      @writer.call(str)
    end

    alias print write

    def <<(str)
      write str
      self
    end

    def puts(str = '')
      write str.chomp("\n") + "\n"
    end

    def printf(*args)
      write sprintf(*args)
    end
  end


  class ReadAdapter   #:nodoc: internal use only
    def initialize(block)
      @block = block
    end

    def inspect
      "#<#{self.class}>"
    end

    def <<(str)
      call_block(str, &@block) if @block
    end

    private

    # This method is needed because @block must be called by yield,
    # not Proc#call.  You can see difference when using `break' in
    # the block.
    def call_block(str)
      yield str
    end
  end


  module NetPrivate   #:nodoc: obsolete
    Socket = ::Net::InternetMessageIO
  end

end   # module Net
