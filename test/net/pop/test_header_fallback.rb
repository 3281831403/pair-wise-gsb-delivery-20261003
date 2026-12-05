# frozen_string_literal: true
require 'net/pop'
require 'test/unit'
require 'socket'

class TestPOPHeaderFallback < Test::Unit::TestCase
  def setup
    @user = 'user'
    @password = 'pass'
  end

  def test_top_header_is_unchanged_and_keeps_chunk_boundaries
    header = "Subject: top\r\nX-Folded: one\r\n two\r\n\r\n"
    handler = lambda do |command, sock|
      return false unless command.start_with?('TOP ')
      write_chunks(sock, [
        "+OK\r\n",
        "Subject: top\r",
        "\n",
        "X-Folded: one\r\n two\r\n",
        "\r",
        "\n",
        ".\r\n"
      ])
      true
    end

    with_pop(handler) do |pop, server|
      result = pop.mails.first.header

      assert_equal(header, result)
      assert_kind_of(String, result)
      assert_equal(:top, result.header_command)
      assert_equal(header.bytesize, result.header_bytes_read)
      assert_equal(header.bytesize, result.header_bytes_retained)
      assert_true(result.header_complete?)
      assert_false(result.header_truncated?)
      assert_true(result.connection_usable?)
      assert_false(result.fallback?)

      assert_equal(1, stat_after_header(pop))
      assert_commands(server, ['USER user', 'PASS pass', 'STAT', 'LIST',
                               'TOP 1 0', 'STAT'])
    end
  end

  def test_fallback_drains_body_and_subsequent_stat_gets_its_own_reply
    header = "Subject: hello\r\nX-Folded: a\r\n b\r\n\r\n"
    body_chunks = [
      "body-one\r\n",
      "body-two\r\n",
      "..\r\n",
      "..dot-stuffed\r\n",
      "body-four\r\n",
      "body-five\r\n",
      "body-six\r\n"
    ]
    handler = lambda do |command, sock|
      if command.start_with?('TOP ')
        sock.write("-ERR TOP not implemented\r\n")
        true
      elsif command.start_with?('RETR ')
        write_chunks(sock, [
          "+OK 200 octets\r\n",
          "Subject: hello\r\n",
          "X-Folded: a\r",
          "\n b\r\n",
          "\r",
          "\n",
          *body_chunks,
          ".\r\n"
        ])
        true
      else
        false
      end
    end

    with_pop(handler, header_fallback: true) do |pop, server|
      result = pop.mails.first.header

      assert_equal(header, result)
      assert_equal(:retr, result.header_command)
      assert_true(result.fallback?)
      assert_equal(header.bytesize, result.header_bytes_read)
      assert_true(result.header_complete?)
      assert_true(result.connection_usable?)
      assert_operator(result.body_bytes_discarded, :>, 0)
      expected_body_bytes = body_chunks.inject(0) do |total, chunk|
        total + chunk.delete_prefix('.').bytesize
      end
      assert_equal(expected_body_bytes, result.body_bytes_discarded)

      assert_equal(1, stat_after_header(pop))
      assert_commands(server, ['USER user', 'PASS pass', 'STAT', 'LIST',
                               'TOP 1 0', 'RETR 1', 'STAT'])
    end
  end

  def test_fallback_is_opt_in
    handler = lambda do |command, sock|
      return false unless command.start_with?('TOP ')
      sock.write("-ERR TOP not implemented\r\n")
      true
    end

    with_pop(handler) do |pop, server|
      error = assert_raise(Net::POPError) do
        pop.mails.first.header
      end
      assert_equal('-ERR TOP not implemented', error.message)
      refute_any_command(server, 'RETR ')
      assert_commands(server, ['USER user', 'PASS pass', 'STAT', 'LIST',
                               'TOP 1 0'])
    end
  end

  def test_permission_error_is_not_retried
    handler = lambda do |command, sock|
      return false unless command.start_with?('TOP ')
      sock.write("-ERR permission denied\r\n")
      true
    end

    with_pop(handler, header_fallback: true) do |pop, server|
      error = assert_raise(Net::POPError) do
        pop.mails.first.header
      end
      assert_equal('-ERR permission denied', error.message)
      refute_any_command(server, 'RETR ')
    end
  end

  def test_temporary_error_is_not_retried
    handler = lambda do |command, sock|
      return false unless command.start_with?('TOP ')
      sock.write("-ERR temporary failure; try later\r\n")
      true
    end

    with_pop(handler, header_fallback: true) do |pop, server|
      error = assert_raise(Net::POPError) do
        pop.mails.first.header
      end
      assert_equal('-ERR temporary failure; try later', error.message)
      refute_any_command(server, 'RETR ')
    end
  end

  def test_disconnect_keeps_the_real_error_and_does_not_retry
    handler = lambda do |command, sock|
      return false unless command.start_with?('TOP ')
      sock.close
      true
    end

    with_pop(handler, header_fallback: true) do |pop, server|
      assert_raise(EOFError) do
        pop.mails.first.header
      end
      refute_any_command(server, 'RETR ')
    end
  end

  def test_retr_error_is_reported_instead_of_top_error
    handler = lambda do |command, sock|
      if command.start_with?('TOP ')
        sock.write("-ERR TOP not implemented\r\n")
        true
      elsif command.start_with?('RETR ')
        sock.write("-ERR permission denied\r\n")
        true
      else
        false
      end
    end

    with_pop(handler, header_fallback: true) do |pop, server|
      error = assert_raise(Net::POPError) do
        pop.mails.first.header
      end
      assert_equal('-ERR permission denied', error.message)
      assert_commands(server, ['USER user', 'PASS pass', 'STAT', 'LIST',
                               'TOP 1 0', 'RETR 1'])
    end
  end

  def test_header_limit_returns_prefix_and_reports_where_reading_stopped
    header = "Subject: a long header\r\nX-Folded: first\r\n second\r\n\r\n"
    limit = 20
    handler = lambda do |command, sock|
      if command.start_with?('TOP ')
        sock.write("-ERR TOP not implemented\r\n")
        true
      elsif command.start_with?('RETR ')
        write_chunks(sock, [
          "+OK 200 octets\r\n",
          "Subject: a long header\r\n",
          "X-Folded: first\r\n second\r\n",
          "\r\n",
          "body-one\r\n",
          "body-two\r\n",
          "body-three\r\n",
          ".\r\n"
        ])
        true
      else
        false
      end
    end

    with_pop(handler, header_fallback: true, max_header_bytes: limit) do |pop, server|
      result = pop.mails.first.header

      assert_equal(header.byteslice(0, limit), result)
      assert_equal(header.bytesize, result.header_bytes_read)
      assert_equal(limit, result.header_bytes_retained)
      assert_equal(limit, result.header_limit)
      assert_true(result.header_complete?)
      assert_true(result.header_truncated?)
      assert_true(result.connection_usable?)
      assert_equal(1, stat_after_header(pop))
    end
  end

  def test_folded_line_ending_exactly_at_limit_is_confirmed_by_next_separator
    header = "Subject: x\r\nX-Folded: abc\r\n next\r\n\r\n"
    boundary = header.index("X-Folded: abc") + "X-Folded: abc".bytesize
    handler = lambda do |command, sock|
      return false unless command.start_with?('RETR ')
      write_chunks(sock, [
        "+OK 100 octets\r\n",
        "Subject: x\r\n",
        "X-Folded: abc\r",
        "\n next\r",
        "\n\r",
        "\n",
        "body\r\n",
        ".\r\n"
      ])
      true
    end

    with_pop(lambda do |command, sock|
      if command.start_with?('TOP ')
        sock.write("-ERR not implemented\r\n")
        true
      else
        handler.call(command, sock)
      end
    end, header_fallback: true, max_header_bytes: boundary) do |pop, server|
      result = pop.mails.first.header

      assert_equal(header.byteslice(0, boundary), result)
      assert_equal(header.bytesize, result.header_bytes_read)
      assert_true(result.header_complete?)
      assert_true(result.connection_usable?)
      assert_equal(1, stat_after_header(pop))
    end
  end

  def test_exact_header_size_limit_is_not_truncated
    header = "Subject: tiny\r\n\r\n"
    handler = lambda do |command, sock|
      return false unless command.start_with?('TOP ')
      write_chunks(sock, ["+OK\r\n", header, ".\r\n"])
      true
    end

    with_pop(handler, max_header_bytes: header.bytesize) do |pop, _server|
      result = pop.mails.first.header

      assert_equal(header, result)
      assert_equal(header.bytesize, result.header_bytes_read)
      assert_equal(header.bytesize, result.header_bytes_retained)
      assert_true(result.header_complete?)
      assert_false(result.header_truncated?)
      assert_true(result.connection_usable?)
    end
  end

  def test_legacy_command_fallback_handles_split_blank_line
    header = "Subject: fake\r\nX-Folded: one\r\n two\r\n\r\n"
    command = Object.new
    def command.top(_number, _lines)
      raise Net::POPError, '-ERR TOP not implemented'
    end
    def command.retr(_number)
      yield "Subject: fake\r"
      yield "\nX-Folded: one\r\n two\r\n"
      yield "\r"
      yield "\nbody\r\n.\r\n"
    end

    pop = Net::POP3.new('localhost', 110, false, header_fallback: true)
    mail = Net::POPMail.new(1, 100, pop, command)
    result = mail.header

    assert_equal(header, result)
    assert_equal(:retr, result.header_command)
    assert_true(result.fallback?)
    assert_true(result.header_complete?)
    assert_true(result.connection_usable?)
  end

  def test_per_message_and_per_call_options_override_session_defaults
    header = "Subject: override\r\n\r\n"
    handler = lambda do |command, sock|
      if command.start_with?('TOP ')
        sock.write("-ERR TOP not implemented\r\n")
        true
      elsif command.start_with?('RETR ')
        write_chunks(sock, ["+OK\r\n", header, "body\r\n", ".\r\n"])
        true
      else
        false
      end
    end

    with_pop(handler) do |pop, server|
      mail = pop.mails.first
      mail.header_fallback = true
      mail.header_limit = 8

      result = mail.header
      assert_equal('Subject:', result)
      assert_equal(:retr, result.header_command)
      assert_true(result.fallback?)
      assert_true(result.header_truncated?)
      assert_true(result.connection_usable?)

      per_call = mail.header(limit: header.bytesize)
      assert_equal(header, per_call)
      refute_any_command(server, 'RSET')
    end
  end

  private

  def with_pop(handler, **options)
    server = ScriptedPOP3Server.new(&handler)
    pop = Net::POP3.new('127.0.0.1', server.port, false, **options)
    begin
      pop.start(@user, @password)
      yield pop, server
    ensure
      begin
        pop.finish if pop.started?
      rescue IOError, SystemCallError
        # A disconnect test intentionally leaves the socket unusable.
      end
      server.finish
    end
  end

  def stat_after_header(pop)
    pop.instance_variable_set(:@n_mails, nil)
    pop.n_mails
  end

  def assert_commands(server, expected)
    # QUIT may or may not have been observed yet; compare the prefix.
    assert_equal(expected, server.commands.reject { |c| c == 'QUIT' })
  end

  def refute_any_command(server, prefix)
    assert_equal([], server.commands.select { |c| c.start_with?(prefix) })
  end

  def write_chunks(sock, chunks)
    chunks.each do |chunk|
      sock.write(chunk)
      sock.flush
      sleep 0.005
    end
  end

  class ScriptedPOP3Server
    attr_reader :port, :commands

    def initialize(&handler)
      @handler = handler
      @commands = []
      @error = nil
      @server = TCPServer.new('127.0.0.1', 0)
      @port = @server.addr[1]
      @thread = Thread.new { serve }
    end

    def finish
      @thread.join(10) or raise 'scripted POP3 server did not finish'
      raise @error if @error
    ensure
      begin
        @server.close
      rescue IOError
        # already closed
      end
    end

    private

    def serve
      sock = @server.accept
      sock.write("+OK ready\r\n")
      while !sock.closed? && (line = sock.gets)
        command = line.chomp
        @commands << command
        if command.start_with?('USER ')
          sock.write("+OK\r\n")
        elsif command.start_with?('PASS ')
          sock.write("+OK\r\n")
        elsif command == 'QUIT'
          sock.write("+OK bye\r\n")
          break
        elsif command.start_with?('STAT')
          sock.write("+OK 1 200\r\n")
        elsif command.start_with?('LIST')
          sock.write("+OK 1 200\r\n1 200\r\n.\r\n")
        elsif @handler && @handler.call(command, sock)
          next
        else
          sock.write("-ERR unexpected command\r\n")
        end
      end
    rescue Exception => error
      @error = error
    ensure
      begin
        sock.close
      rescue IOError
        # closed by a disconnect test
      end
    end
  end
end
