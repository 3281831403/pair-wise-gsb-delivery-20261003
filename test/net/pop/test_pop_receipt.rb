# frozen_string_literal: true
require 'net/pop'
require 'test/unit'

class TestPOPReceipt < Test::Unit::TestCase
  UID_W = 'UID-W'

  # A scripted POP3 server that records every command it receives and
  # can be told to drop the connection instead of answering QUIT.
  class ScriptedServer
    attr_reader :port, :received

    def initialize(quit: :reply)
      @quit_behavior = quit
      @received = []
      @listener = TCPServer.new('127.0.0.1', 0)
      @port = @listener.addr[1]
    end

    def start
      @thread = Thread.start do
        sock = @listener.accept
        begin
          sock.print "+OK ready\r\n"
          while line = sock.gets
            @received << line.strip
            case line
            when /\AUSER /, /\APASS /
              sock.print "+OK\r\n"
            when /\ASTAT/
              sock.print "+OK 1 100\r\n"
            when /\ALIST/
              sock.print "+OK\r\n1 100\r\n.\r\n"
            when /\AUIDL/
              sock.print "+OK\r\n1 #{UID_W}\r\n.\r\n"
            when /\ADELE 1/
              sock.print "+OK marked\r\n"
            when /\ARSET/
              sock.print "+OK reset\r\n"
            when /\AQUIT/
              sock.print "+OK bye\r\n" if @quit_behavior == :reply
              break
            else
              sock.print "-ERR command not recognized\r\n"
            end
          end
        ensure
          sock.close
        end
      end
    end

    def join
      @thread.join
      @listener.close
    end
  end

  def run_session(server, &block)
    server.start
    pop = Net::POP3.new('127.0.0.1', server.port)
    begin
      pop.start('user', 'pass')
      yield pop
    ensure
      server.join
    end
  end

  def test_receipt_quit_unconfirmed_on_disconnect
    server = ScriptedServer.new(quit: :drop)
    pop = nil
    error = assert_raise(EOFError) do
      run_session(server) do |session|
        pop = session
        mail = session.mails.first
        assert_equal UID_W, mail.unique_id
        mail.delete
        session.finish
      end
    end
    assert_kind_of EOFError, error

    # the connection is over and the session state is gone
    assert_not_predicate pop, :started?

    # the server really saw DELE and QUIT before dropping
    assert_include server.received, 'DELE 1'
    assert_include server.received, 'QUIT'

    receipt = pop.deletion_receipt
    assert_predicate receipt, :quit_unconfirmed?
    assert_not_predicate receipt, :quit_confirmed?
    assert_equal [UID_W], receipt.pending_uids
    assert_equal [], receipt.confirmed_uids
    entry = receipt.entries.find {|e| e.uid == UID_W }
    assert_predicate entry, :marked?
  end

  def test_receipt_confirmed_on_successful_quit
    server = ScriptedServer.new(quit: :reply)
    pop = nil
    run_session(server) do |session|
      pop = session
      mail = session.mails.first
      mail.unique_id
      mail.delete
      session.finish
    end

    assert_include server.received, 'DELE 1'
    assert_include server.received, 'QUIT'

    receipt = pop.deletion_receipt
    assert_predicate receipt, :quit_confirmed?
    assert_equal [], receipt.pending_uids
    assert_equal [UID_W], receipt.confirmed_uids
    assert_predicate receipt.entries.first, :confirmed?
  end

  def test_receipt_reset_marks_recovered
    server = ScriptedServer.new(quit: :reply)
    pop = nil
    run_session(server) do |session|
      pop = session
      mail = session.mails.first
      mail.unique_id
      mail.delete
      session.reset
      session.finish
    end

    assert_include server.received, 'DELE 1'
    assert_include server.received, 'RSET'

    receipt = pop.deletion_receipt
    assert_predicate receipt, :quit_confirmed?
    assert_equal [UID_W], receipt.reset_uids
    assert_equal [], receipt.confirmed_uids
    assert_equal [], receipt.pending_uids
    assert_predicate receipt.entries.first, :reset?
  end

  def test_receipt_reconcile_finds_uid_still_present
    server = ScriptedServer.new(quit: :drop)
    pop = nil
    assert_raise(EOFError) do
      run_session(server) do |session|
        pop = session
        mail = session.mails.first
        mail.unique_id
        mail.delete
        session.finish
      end
    end
    receipt = pop.deletion_receipt

    # a later check lists the uid again: the mark was not committed
    result = receipt.reconcile([UID_W])
    assert_equal [UID_W], result[:still_present]
    assert_equal [], result[:absent]
    assert_equal :still_present, receipt.evidence_for(UID_W)

    # the receipt itself stays unconfirmed and never re-sent DELE
    assert_predicate receipt, :quit_unconfirmed?
    assert_equal [UID_W], receipt.pending_uids
    assert_equal 1, server.received.count('DELE 1')
  end

  def test_receipt_survives_failed_later_check
    server = ScriptedServer.new(quit: :drop)
    pop = nil
    assert_raise(EOFError) do
      run_session(server) do |session|
        pop = session
        mail = session.mails.first
        mail.unique_id
        mail.delete
        session.finish
      end
    end
    receipt = pop.deletion_receipt

    # the later check itself fails (here: the server is unreachable)
    assert_raise(Errno::ECONNREFUSED) do
      Net::POP3.start('127.0.0.1', server.port, 'user', 'pass') {}
    end

    # the receipt still stands on its own: no new session was needed
    # to read it, and nothing was reconciled
    assert_predicate receipt, :quit_unconfirmed?
    assert_equal [UID_W], receipt.pending_uids
    assert_nil receipt.evidence_for(UID_W)
  end
end
