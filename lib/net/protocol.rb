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
      @io.respond_to?(:closed?) && @io.closed?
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

    # Starts an explicit, resumable write of +strs+ and hands back a
    # Net::BufferedIO::WriteWaiter without touching the behavior of #write.
    # The caller drives the first attempt (and every later one) through the
    # waiter, which records exactly which fragment has been accepted and
    # never invents a position for a fragment it cannot account for.
    def start_write(*strs)
      WriteWaiter.new(self, strs)
    end

    alias submit_write start_write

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

    # Value object describing how far a WriteWaiter has got. It is a snapshot,
    # so reading it never writes to the connection.
    #
    # +bytes+ is the number of bytes confirmed on the wire. When the last
    # accepted byte ends a whole fragment, +fragment+ is the index of the next
    # fragment to send and +offset+ is zero. When a fragment was only partly
    # accepted, +fragment+ is its index and +offset+ is the position inside it.
    # If the underlying IO cannot say whether the fragment in flight was
    # accepted, +fragment+ and +offset+ are +nil+ rather than a guessed spot.
    class WriteProgress
      def initialize(bytes, fragment, offset, resumable, settled)
        @bytes = bytes
        @fragment = fragment
        @offset = offset
        @resumable = resumable
        @settled = settled
      end

      attr_reader :bytes, :fragment, :offset

      def resumable?
        @resumable
      end

      alias can_continue? resumable?

      # True once every fragment has been accepted, after which every query
      # keeps answering the same snapshot and no further bytes are sent.
      def settled?
        @settled
      end

      alias complete? settled?

      def inspect
        "#<#{self.class} bytes=#{@bytes} fragment=#{@fragment.inspect} offset=#{@offset.inspect} resumable=#{@resumable} settled=#{@settled}>"
      end
    end

    # Drives one explicit multi-fragment write and remembers the confirmed
    # position so it can be continued after a Net::WriteTimeout instead of
    # resending the whole payload. A single waiter settles the write once;
    # repeated queries and waits after that are idempotent and send nothing.
    class WriteWaiter
      def initialize(buffered_io, strs)
        @io = buffered_io
        @strs = strs
        @fragment = 0
        @offset = 0
        @bytes = 0
        @resumable = true
        @settled = false
        @snapshot = nil
        @running = false
      end

      # Snapshot of the confirmed progress; never performs IO.
      def progress
        return @snapshot if @snapshot
        WriteProgress.new(@bytes, @fragment, @offset, @resumable, @settled)
      end

      attr_reader :bytes

      def resumable?
        @resumable
      end

      alias can_continue? resumable?

      def settled?
        @settled
      end

      alias complete? settled?

      # Runs until every fragment is accepted and returns the total number of
      # bytes written. A timeout or other IO failure keeps the confirmed
      # position on this waiter, so it can be raised again and retried.
      def wait
        continue
      end

      alias join wait

      # Continues from the confirmed position. Already accepted bytes are not
      # sent again, and the write is settled only once. Raises IOError if the
      # position is unknown or the connection can no longer be reused.
      def continue
        return @snapshot.bytes if @settled
        unless @resumable
          raise IOError, "write position is unknown, cannot safely continue"
        end
        if @io.respond_to?(:closed?) && @io.closed?
          mark_not_resumable
          raise IOError, "connection is closed, write cannot continue"
        end
        raise IOError, "a write attempt is already in progress" if @running

        @running = true
        begin
          run_attempt
        ensure
          @running = false
        end

        settle if @fragment == @strs.size
        @bytes
      end

      alias resume continue

      private

      def run_attempt
        strs = @strs
        while @fragment < strs.size
          str = strs[@fragment].byteslice(@offset..-1)
          begin
            accepted = @io.io.write_nonblock(str, exception: false)
          rescue IOError, SystemCallError
            # The IO may have swallowed some of +str+ without reporting it.
            # Report the bytes already confirmed and refuse to guess here.
            mark_unknown
            raise
          end

          case accepted
          when Integer
            @bytes += accepted
            remaining = str.bytesize - accepted
            if remaining == 0
              @fragment += 1
              @offset = 0
            elsif remaining > 0
              @offset += accepted
            else
              mark_unknown
              raise IOError, "underlying write reported #{accepted} bytes for a #{str.bytesize}-byte fragment"
            end
          when :wait_readable
            (io = @io.io.to_io).wait_readable(@io.write_timeout) or raise Net::WriteTimeout.new(io)
          when :wait_writable
            (io = @io.io.to_io).wait_writable(@io.write_timeout) or raise Net::WriteTimeout.new(io)
          end
        end
      end

      def mark_unknown
        @resumable = false
        @fragment = nil
        @offset = nil
      end

      def mark_not_resumable
        @resumable = false
      end

      def settle
        @settled = true
        @snapshot = progress.freeze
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
