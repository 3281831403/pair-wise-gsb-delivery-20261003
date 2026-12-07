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

  class ReadLimitExceeded < ProtocolError
    # Offset, relative to the unconsumed read buffer, at which scanning can
    # resume once the caller allows a wider limit. This is the start of the
    # earliest bytes that could still grow into a terminator; everything
    # before them is known to contain no boundary. It is nil when the
    # single-terminator Net::BufferedIO#readuntil raises, and always present
    # for Net::BufferedIO#readuntil_any.
    attr_reader :resume_at

    def initialize(message = nil, resume_at: nil)
      super(message)
      @resume_at = resume_at
    end
  end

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
      validate_readuntil_limit(limit)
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

    # Reads up to the earliest of several +terminators+, which may share a
    # prefix. At one position the longest terminator that is fully present
    # wins, so with "END" and "END+" a buffer ending in "END" keeps waiting
    # while "END+" is confirmed as soon as the "+" arrives. A terminator
    # ending earlier is never skipped to look for a longer one later.
    #
    # Returns [data, terminator], where data ends with the terminator that
    # actually matched. With ignore_eof and no terminator before the stream
    # ends, returns [remaining_buffer, nil].
    #
    # limit, when given, bounds the returned data including the terminator,
    # exactly as for #readuntil. If no terminator can be confirmed inside
    # the budget the call raises ReadLimitExceeded without consuming
    # anything. The exception's ReadLimitExceeded#resume_at is the offset
    # from the current buffer where a retry under a wider limit can resume:
    # it points at the earliest partial terminator. When a shorter
    # terminator is fully present and fits the limit, it is returned even
    # though a longer form would not fit.
    def readuntil_any(terminators, ignore_eof = false, limit: nil)
      validate_readuntil_limit(limit)
      terms = Array(terminators).map do |term|
        term = term.to_str
        raise ArgumentError, "empty terminator" if term.empty?
        term.dup.b.freeze
      end.uniq.sort_by { |term| -term.bytesize }
      raise ArgumentError, "at least one terminator is required" if terms.empty?

      search_start = @rbuf_offset
      begin
        while true
          # Earliest position at which any terminator is fully present.
          # terms is longest first, so among hits at the same position the
          # longest form is chosen first.
          found_idx = nil
          found_term = nil
          terms.each do |term|
            idx = @rbuf.index(term, search_start)
            next unless idx
            if found_idx.nil? || idx < found_idx
              found_idx = idx
              found_term = term
            end
          end

          if found_idx
            # A longer term sharing this position as a prefix keeps the
            # boundary open only while its trailing bytes have not all
            # arrived. Once the buffer reaches the longer term's end, the
            # search above either confirmed it or ruled it out.
            pending_longer = terms.any? do |term|
              next false unless term.bytesize > found_term.bytesize
              next false unless term.start_with?(found_term)
              @rbuf.bytesize < found_idx + term.bytesize
            end
            if pending_longer
              # Fill first: at EOF the rescue below confirms the short
              # terminator. If more bytes arrive, the longest possible
              # form here decides whether the budget can still hold it.
              search_start = found_idx
              rbuf_fill
              longest_here = terms.select do |term|
                term.start_with?(found_term)
              end.max_by(&:bytesize)
              if limit &&
                 found_idx + longest_here.bytesize - @rbuf_offset > limit
                raise ReadLimitExceeded.new(
                  "exceeded the #{limit} byte read limit",
                  resume_at: found_idx - @rbuf_offset
                )
              end
              next
            end

            data_len = found_idx + found_term.bytesize - @rbuf_offset
            if limit.nil? || data_len <= limit
              return [rbuf_consume(data_len), found_term.dup]
            end

            # The confirmed terminator runs past the budget. One of its
            # prefix terminators fully present at the same place and
            # inside the budget makes a shorter boundary certain.
            shorter = terms.find do |term|
              term.bytesize < found_term.bytesize &&
                found_term.start_with?(term) &&
                found_idx + term.bytesize - @rbuf_offset <= limit &&
                @rbuf.byteslice(found_idx, term.bytesize) == term
            end
            if shorter
              data_len = found_idx + shorter.bytesize - @rbuf_offset
              return [rbuf_consume(data_len), shorter.dup]
            end

            raise ReadLimitExceeded.new(
              "exceeded the #{limit} byte read limit",
              resume_at: found_idx - @rbuf_offset
            )
          end

          if limit && rbuf_size > limit
            raise ReadLimitExceeded.new(
              "exceeded the #{limit} byte read limit",
              resume_at: readuntil_resume_offset(terms)
            )
          end

          # Rewind to the earliest byte that could still start a
          # terminator so one split across reads is not missed.
          search_start =
            [@rbuf.bytesize - terms.first.bytesize + 1, @rbuf_offset].max
          rbuf_fill
        end
      rescue EOFError
        # The stream ended while a longer form was still possible. Rescan
        # the buffer for the earliest fully present terminator: at EOF the
        # longer forms are now impossible, so the short one is certain.
        final_idx = nil
        final_term = nil
        terms.each do |term|
          idx = @rbuf.index(term, @rbuf_offset)
          next unless idx
          if final_idx.nil? || idx < final_idx
            final_idx = idx
            final_term = term
          end
        end
        if final_idx
          data_len = final_idx + final_term.bytesize - @rbuf_offset
          if limit.nil? || data_len <= limit
            return [rbuf_consume(data_len), final_term.dup]
          end
          raise ReadLimitExceeded.new(
            "exceeded the #{limit} byte read limit",
            resume_at: final_idx - @rbuf_offset
          )
        end
        raise unless ignore_eof
        return [rbuf_consume, nil]
      end
    end

    private

    BUFSIZE = 1024 * 16

    def validate_readuntil_limit(limit)
      return if limit.nil?
      return if Integer === limit && limit > 0
      # Integer === calls nothing on limit, and only an Integer is
      # echoed back, so validation never runs the caller's code.
      got = Integer === limit ? limit : "a non-Integer"
      raise ArgumentError, "limit must be a positive Integer, got #{got}"
    end

    # Offset from the start of the unconsumed buffer at which a terminator
    # could still begin. Bytes before it cannot start even a partial match,
    # so a retry can skip them when deciding whether the bound was reached.
    def readuntil_resume_offset(terms)
      window_start =
        [@rbuf_offset, @rbuf.bytesize - terms.first.bytesize + 1].max
      (window_start...@rbuf.bytesize).each do |pos|
        terms.each do |term|
          available = @rbuf.bytesize - pos
          if available >= term.bytesize
            if @rbuf.byteslice(pos, term.bytesize) == term
              return pos - @rbuf_offset
            end
          elsif term.start_with?(@rbuf.byteslice(pos, available))
            return pos - @rbuf_offset
          end
        end
      end
      rbuf_size
    end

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
