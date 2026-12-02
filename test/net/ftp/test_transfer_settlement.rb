# frozen_string_literal: true

require "net/ftp"
require "test/unit"
require "stringio"

# Regression tests for the control-connection housekeeping that follows a data
# transfer.  The FTP object is driven entirely through ordered, in-memory
# connections so that the exact sequence of replies is deterministic.
class TransferSettlementTest < Test::Unit::TestCase
  # Error raised by a local data handler, simulating a failed local write.
  class LocalWriteError < StandardError; end

  # A control connection which serves the scripted replies in order and keeps
  # the commands the client sent.  #eof? becomes true once every reply has been
  # consumed so that the FTP client never blocks waiting for another one.
  class ScriptedControlSocket
    attr_reader :commands

    def initialize(replies)
      @io = StringIO.new(replies.join)
      @commands = []
    end

    def write_nonblock(data, *_args)
      @commands << data
      data.bytesize
    end

    def read_nonblock(maxlen, buf = nil, exception: true)
      chunk = @io.read_nonblock(maxlen, buf, exception: false)
      if chunk.nil? && exception
        raise EOFError, "end of file reached"
      end
      chunk
    end

    def eof?
      @io.eof?
    end

    def wait_readable(timeout = nil)
      @io.eof? ? nil : self
    end

    def close
    end

    def closed?
      false
    end

    def shutdown(*args)
    end

    def send(message, flags)
      write(message)
    end

    def local_address
      Addrinfo.tcp("127.0.0.1", 21)
    end

    def remote_address
      Addrinfo.tcp("127.0.0.1", 21)
    end
  end

  # A data connection which yields a fixed payload once and then reaches EOF.
  class ScriptedDataSocket < StringIO
    def initialize(payload)
      super(payload.b)
    end

    def shutdown(*args)
    end

    def read_timeout=(sec)
    end
  end

  # The proxy sends 426 (connection closed; transfer aborted) followed by the
  # final 226 of the aborted RETR.  The next, unrelated command gets its own
  # 200, which must not be swallowed by the transfer cleanup.
  def test_retrbinary_local_error_drains_two_phase_replies
    control = ScriptedControlSocket.new([
      "200 PORT command successful.\r\n",
      "150 Opening BINARY mode data connection.\r\n",
      "426 Connection closed; transfer aborted.\r\n",
      "226 Closing data connection.\r\n",
      "200 NOOP command successful.\r\n",
    ])
    ftp = build_ftp(control, ScriptedDataSocket.new("chunk"))

    assert_raise(LocalWriteError) do
      ftp.retrbinary("RETR foo", 1024) do |_data|
        raise LocalWriteError, "local-write"
      end
    end

    assert_equal(["426 Connection closed; transfer aborted.\n",
                  "226 Closing data connection.\n"],
                 ftp.transfer_responses)
    assert_equal("226", ftp.last_response_code)

    # The control connection is clean again: the next command reads its own 200.
    resp = ftp.sendcmd("NOOP")
    assert_equal("200 NOOP command successful.\n", resp)
    assert_equal(["PORT 127,0,0,1,0,0\r\n", "RETR foo\r\n", "NOOP\r\n"],
                 control.commands)
  ensure
    ftp&.close
  end

  # Some servers only emit the single final reply.  The cleanup must stop after
  # reading it instead of blocking while waiting for a second, missing reply.
  def test_retrbinary_local_error_with_single_final_reply
    control = ScriptedControlSocket.new([
      "200 PORT command successful.\r\n",
      "150 Opening BINARY mode data connection.\r\n",
      "226 Transfer complete.\r\n",
      "200 NOOP command successful.\r\n",
    ])
    ftp = build_ftp(control, ScriptedDataSocket.new("chunk"))

    assert_raise(LocalWriteError) do
      ftp.retrbinary("RETR foo", 1024) do |_data|
        raise LocalWriteError, "local-write"
      end
    end

    assert_equal(["226 Transfer complete.\n"], ftp.transfer_responses)
    assert_equal("200 NOOP command successful.\n", ftp.sendcmd("NOOP"))
  ensure
    ftp&.close
  end

  # If the control channel drops halfway through the aborted transfer there is
  # no end reply to wait for.  The cleanup must not hang and must still surface
  # the original data-handler error.
  def test_retrbinary_local_error_with_disconnected_control_channel
    control = ScriptedControlSocket.new([
      "200 PORT command successful.\r\n",
      "150 Opening BINARY mode data connection.\r\n",
    ])
    ftp = build_ftp(control, ScriptedDataSocket.new("chunk"))

    assert_raise(LocalWriteError) do
      ftp.retrbinary("RETR foo", 1024) do |_data|
        raise LocalWriteError, "local-write"
      end
    end

    assert_equal([], ftp.transfer_responses)
  ensure
    ftp&.close
  end

  # On a successful transfer the single final reply is still recorded, and the
  # method returns normally without raising.
  def test_retrbinary_success_records_final_reply
    control = ScriptedControlSocket.new([
      "200 PORT command successful.\r\n",
      "150 Opening BINARY mode data connection.\r\n",
      "226 Transfer complete.\r\n",
    ])
    data = ScriptedDataSocket.new("chunk")
    ftp = build_ftp(control, data)

    received = +""
    ftp.retrbinary("RETR foo", 1024) do |chunk|
      received << chunk
    end

    assert_equal("chunk", received)
    assert_equal(["226 Transfer complete.\n"], ftp.transfer_responses)
    assert_equal("226", ftp.last_response_code)
  ensure
    ftp&.close
  end

  private

  def build_ftp(control_socket, data_socket)
    ftp = Net::FTP.new
    ftp.instance_variable_set(:@passive, false)
    ftp.instance_variable_set(:@logged_in, true)
    ftp.instance_variable_set(:@sock,
                               Net::FTP::BufferedSocket.new(control_socket))
    # Drive the command/reply handshake through the in-memory control
    # connection and hand back the in-memory data connection, avoiding any
    # real TCP server.
    ftp.define_singleton_method(:transfercmd) do |cmd, _rest_offset = nil|
      putline("PORT 127,0,0,1,0,0")
      voidresp
      putline(cmd)
      resp = getresp
      raise Net::FTPReplyError, resp unless resp.start_with?("1")
      data_socket
    end
    ftp
  end
end
