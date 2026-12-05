# frozen_string_literal: true
require 'net/pop'
require 'test/unit'

class TestPOPDeferredQueue < Test::Unit::TestCase
  class ScriptSocket
    attr_reader :writes, :sequence

    def initialize(lines, messages, listings = [])
      @lines = lines.dup
      @messages = messages.dup
      @listings = listings.dup
      @writes = []
      @sequence = []
      @closed = false
    end

    def readline
      line = @lines.shift
      raise line if line.is_a?(Exception)
      raise EOFError, 'missing reply' unless line
      line
    end

    def writeline(line)
      @writes << line
      @sequence << line
    end

    def each_message_chunk
      chunks = @messages.shift
      raise EOFError, 'missing message chunks' unless chunks
      chunks.each do |chunk|
        raise chunk if chunk.is_a?(Exception)
        @sequence << chunk
        yield chunk
      end
      @sequence << 'finished'
    end

    def each_list_item
      listing = @listings.shift
      raise EOFError, 'missing listing items' unless listing
      listing.each {|item| yield item }
    end

    def closed?
      @closed
    end

    def close
      @closed = true
    end
  end

  def test_nested_result_waits_for_multiline_end
    socket = ScriptSocket.new(
      ['+OK one', '+OK retr', '+OK 2 40'],
      [%w[first second]]
    )
    pop, command = attached(socket)
    mail = Net::POPMail.new(1, 20, pop, command)
    pending = nil

    mail.pop do |chunk|
      next unless chunk == 'first'
      pending = pop.n_mails
      assert_raise(Net::POPDeferredError) { pending.value }
    end

    assert_equal 2, pending.value
    assert_equal(
      ['RETR 1', 'first', 'second', 'finished', 'STAT'],
      socket.sequence
    )
    assert_equal 2, pop.n_mails
  end

  def test_sync_command_after_multiline_response
    socket = ScriptSocket.new(
      ['+OK one', '+OK retr', '+OK 2 40'],
      [%w[first second]]
    )
    pop, command = attached(socket)
    mail = Net::POPMail.new(1, 20, pop, command)

    mail.pop {|_chunk| }

    assert_equal 2, pop.n_mails
    assert_equal(
      ['RETR 1', 'first', 'second', 'finished', 'STAT'],
      socket.sequence
    )
  end

  def test_cancelled_command_is_not_written
    socket = ScriptSocket.new(
      ['+OK one', '+OK retr', '+OK 2 40'],
      [%w[first second]]
    )
    pop, command = attached(socket)
    mail = Net::POPMail.new(1, 20, pop, command)
    kept = nil
    cancelled = nil

    mail.pop do |chunk|
      next unless chunk == 'first'
      kept = pop.n_mails
      cancelled = pop.n_bytes
      assert_equal true, cancelled.cancel
    end

    assert_equal 2, kept.value
    assert_raise(Net::POPCommandCancelledError) { cancelled.value }
    assert_equal ['RETR 1', 'STAT'], socket.writes
  end

  def test_queued_command_keeps_its_own_failure
    socket = ScriptSocket.new(
      ['+OK one', '+OK retr', '-ERR stat unavailable'],
      [%w[first second]]
    )
    pop, command = attached(socket)
    mail = Net::POPMail.new(1, 20, pop, command)
    pending = nil

    mail.pop do |chunk|
      pending = pop.n_mails if chunk == 'first'
    end

    assert_raise(Net::POPError) { pending.value }
    assert_equal(
      ['RETR 1', 'first', 'second', 'finished', 'STAT'],
      socket.sequence
    )
  end

  def test_another_message_summary_is_queued
    socket = ScriptSocket.new(
      ['+OK one', '+OK retr', '+OK top'],
      [%w[first second], ['Subject: queued summary']]
    )
    pop, command = attached(socket)
    first = Net::POPMail.new(1, 20, pop, command)
    second = Net::POPMail.new(2, 20, pop, command)
    pop.instance_variable_set(:@mails, [first, second])
    summary = nil

    first.pop do |chunk|
      summary = second.header if chunk == 'first'
    end

    assert_equal 'Subject: queued summary', summary.value
    assert_equal(
      ['RETR 1', 'first', 'second', 'finished', 'TOP 2 0',
       'Subject: queued summary', 'finished'],
      socket.sequence
    )
  end

  def test_lazy_mail_list_and_summary_are_queued_in_order
    socket = ScriptSocket.new(
      ['+OK one', '+OK retr', '+OK 2 50', '+OK list', '+OK top'],
      [%w[first second], ['Subject: lazy summary']],
      [['1 20', '2 30']]
    )
    pop, command = attached(socket)
    first = Net::POPMail.new(1, 20, pop, command)
    summary = nil

    first.pop do |chunk|
      summary = pop.mails[1].header if chunk == 'first'
    end

    assert_equal 'Subject: lazy summary', summary.value
    assert_equal(
      ['RETR 1', 'first', 'second', 'finished',
       'STAT', 'LIST', 'TOP 2 0',
       'Subject: lazy summary', 'finished'],
      socket.sequence
    )
    assert_equal 2, pop.mails.length
  end

  def test_incomplete_response_leaves_unsent_reason
    socket = ScriptSocket.new(
      ['+OK one', '+OK retr'],
      [['first', EOFError.new('end of file reached')]]
    )
    pop, command = attached(socket)
    mail = Net::POPMail.new(1, 20, pop, command)
    pending = nil

    assert_raise(EOFError) do
      mail.pop do |chunk|
        pending = pop.n_mails if chunk == 'first'
      end
    end

    assert_raise(Net::POPCommandNotSentError) { pending.value }
    assert_equal ['RETR 1'], socket.writes
  end

  def test_queued_multiline_request_and_fifo
    socket = ScriptSocket.new(
      ['+OK one', '+OK retr', '+OK retr', '+OK retr', '+OK 2 40'],
      [%w[outer-one outer-two], %w[second-a second-b], %w[third-a third-b]]
    )
    pop, command = attached(socket)
    first = Net::POPMail.new(1, 20, pop, command)
    second = Net::POPMail.new(2, 20, pop, command)
    third = Net::POPMail.new(3, 20, pop, command)
    second_body = +''
    third_body = +''
    later = nil
    second_pending = nil
    third_pending = nil

    first.pop do |chunk|
      next unless chunk == 'outer-one'
      second_pending = second.pop {|part| second_body << part }
      third_pending = third.pop do |part|
        third_body << part
        later ||= pop.n_mails if part == 'third-a'
      end
    end

    assert_equal 'second-asecond-b', second_body
    assert_equal 'third-athird-b', third_body
    assert_equal 2, later.value
    assert_equal(
      ['RETR 1', 'outer-one', 'outer-two', 'finished',
       'RETR 2', 'second-a', 'second-b', 'finished',
       'RETR 3', 'third-a', 'third-b', 'finished', 'STAT'],
      socket.sequence
    )
    assert second_pending.fulfilled?
    assert third_pending.fulfilled?
  end

  private

  def attached(wire)
    pop = Net::POP3.new('local-fixture.invalid')
    command = Net::POP3Command.new(wire)
    pop.instance_variable_set(:@command, command)
    pop.instance_variable_set(:@socket, wire)
    pop.instance_variable_set(:@started, true)
    [pop, command]
  end
end
