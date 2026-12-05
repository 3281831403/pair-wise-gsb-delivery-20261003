# frozen_string_literal: true

require 'test/unit'
require 'net/pop'
require 'socket'

# Exercises cross-session POPMail reference handling:
# * an old reference is explicitly stale after the session generation changes
#   and never authorizes the same sequence position in the new list;
# * recovery by confirmed UID verifies the current UIDL correspondence and
#   rebinds the reference to the new position (W moves from 1 to 2 while Z
#   takes position 1);
# * a reference without confirmed UID cannot be repaired from the current
#   sequence number;
# * command records of two scripted sessions prove which transport/message
#   was actually accessed;
# * references held inside the current session keep their original usage and
#   expose the identity of the successful handshake they were born in.
class TestCrossSessionReference < Test::Unit::TestCase
  # Scripted in-memory POP transport.  +lines+ are the single-line replies
  # consumed in order (the first one is the server greeting read by
  # Net::POP3Command.new).  +listing_batches+ queues the item arrays returned
  # by each LIST/UIDL multi-line read.  +chunk_batches+ queues the chunks
  # yielded by each RETR/TOP message read.
  class ScriptedWire
    attr_reader :writes

    def initialize(lines, listing_batches = [], chunk_batches = [])
      @lines = lines.dup
      @listing_batches = listing_batches.dup
      @chunk_batches = chunk_batches.dup
      @writes = []
      @closed = false
    end

    def readline
      line = @lines.shift
      raise EOFError, 'missing scripted reply' if line.nil?
      line
    end

    def each_list_item
      Array(@listing_batches.shift).each { |item| yield item }
    end

    def each_message_chunk
      Array(@chunk_batches.shift).each { |chunk| yield chunk }
    end

    def writeline(command)
      raise IOError, 'closed scripted transport' if @closed
      @writes << command
    end

    def closed?
      @closed
    end

    def close
      @closed = true
    end
  end

  def attach(pop, wire)
    command = Net::POP3Command.new(wire)
    pop.instance_variable_set(:@command, command)
    pop.instance_variable_set(:@socket, wire)
    pop.instance_variable_set(:@started, true)
    [pop, command]
  end

  # The exact W/Z deciding scenario driven through scripted session wires.
  def test_stale_reference_then_uid_rebind_uses_only_new_position
    old_wire = ScriptedWire.new(
      ['+OK session-1 greeting', '+OK 1 messages', '+OK', '+OK 12 octets'],
      [['1 12'], ['1 W']],
      [['W-body-session-1']]
    )
    pop = Net::POP3.new('local-fixture.invalid')
    _pop, old_command = attach(pop, old_wire)
    pop.instance_variable_set(:@n_mails, 1)

    old_mail = pop.mails.first
    assert_equal(1, old_mail.number)
    assert_nil(old_mail.uid, 'UID is not confirmed until UIDL is read')

    assert_equal('W-body-session-1', old_mail.pop)
    assert_equal('W', old_mail.unique_id)
    origin_id = old_mail.origin_session_id
    assert_equal(old_command.session_identity, origin_id)
    assert_equal(origin_id, old_mail.session_id)
    assert_includes(old_wire.writes, 'LIST')
    assert_includes(old_wire.writes, 'UIDL')
    assert_includes(old_wire.writes, 'RETR 1')

    # Network stall: the old transport is gone and a new session is attached
    # to the same POP3 owner, with the list reordered (Z at 1, W at 2).
    old_wire.close
    new_wire = ScriptedWire.new(
      ['+OK session-2 greeting', '+OK UIDL', '+OK RETR 2', '+OK RETR 1'],
      [['1 Z', '2 W']],
      [['W-body-session-2'], ['Z-body-session-2']]
    )
    _pop, new_command = attach(pop, new_wire)

    assert old_mail.stale?
    assert_not_equal(origin_id, pop.session_id)
    assert_equal(origin_id, old_mail.origin_session_id,
                 'origin handshake identity survives rebinding')

    # Direct use of the old reference yields the explicit invalidation state
    # and must not touch the new session at all.
    assert_equal(Net::POPMail::STALE_REFERENCE, old_mail.pop)
    assert_equal([], new_wire.writes, 'stale read must not write to new session')
    assert_raise(Net::POPStaleReference) { old_mail.pop { |_chunk| } }
    assert_raise(Net::POPStaleReference) { old_mail.delete }
    assert_equal([], new_wire.writes, 'stale delete must not write DELE')

    # A reference that never confirmed a UID cannot be repaired by reusing
    # the current position; no UIDL command is even sent.
    unconfirmed = Net::POPMail.new(1, 10, pop, old_command)
    assert_nil(unconfirmed.uid)
    assert unconfirmed.stale?
    assert_raise(Net::POPUIDRebindError) { unconfirmed.rebind_by_uid }
    assert_equal(1, unconfirmed.number, 'number must not be guessed from new list')
    assert_equal([], new_wire.writes)
    assert_equal(Net::POPMail::STALE_REFERENCE, unconfirmed.pop)

    # Explicit recovery by the fixed UID W: confirm UIDL correspondence,
    # resolve W to position 2, then read only position 2.
    rebound = old_mail.rebind_by_uid
    assert_same(old_mail, rebound)
    assert old_mail.rebound?
    assert_equal(2, old_mail.number)
    assert_equal('W', old_mail.uid)
    assert_equal(new_command.session_identity, old_mail.session_id)
    assert_equal(origin_id, old_mail.origin_session_id)
    assert_equal([{ uid: 'W', number: 2,
                    session_id: new_command.session_identity,
                    previous_session_id: origin_id }],
                 old_mail.rebind_history)

    assert_equal('W-body-session-2', old_mail.pop)
    assert_equal(['UIDL', 'RETR 2'], new_wire.writes.first(2))
    assert_includes(new_wire.writes, 'RETR 2')
    refute_includes(new_wire.writes, 'RETR 1',
                    'rebound W must never access new position 1 (Z)')

    # The current session's own position-1 object keeps the original usage
    # and reaches Z, proving Z was not mistaken for W.
    z_mail = Net::POPMail.new(1, 10, pop, new_command)
    z_mail.uid = 'Z'
    assert_equal('Z-body-session-2', z_mail.pop)
    assert_equal(['UIDL', 'RETR 2', 'RETR 1'], new_wire.writes)
  end

  # End-to-end check over two real loopback POP handshakes with per-session
  # command records and distinct successful-handshake identities.
  def test_two_real_scripted_sessions_record_who_was_accessed
    server = ScriptedPOP3Server.new([
      { greeting: 's1-ready',
        list: [[1, 12]], uidl: [[1, 'W']],
        retr: { 1 => "W-from-session-1\r\n" } },
      { greeting: 's2-ready',
        list: [[1, 10], [2, 12]], uidl: [[1, 'Z'], [2, 'W']],
        retr: { 1 => "Z-from-session-2\r\n", 2 => "W-from-session-2\r\n" } }
    ])

    pop1 = Net::POP3.new('127.0.0.1', server.port)
    begin
      pop1.start('user', 'pass')
      old_mail = pop1.mails.first
      assert_equal("W-from-session-1\r\n", old_mail.pop)
      assert_equal('W', clean_uid(old_mail.unique_id))
      origin_id = old_mail.origin_session_id
      assert_equal(pop1.session_id, origin_id)
      assert_equal(1, pop1.handshake_generation)
      pop1.finish

      assert old_mail.stale?, 'held reference is stale after its session closes'
      assert_equal(origin_id, old_mail.origin_session_id)
      assert_equal(Net::POPMail::STALE_REFERENCE, old_mail.pop)
      assert_equal([], server.command_logs[1].grep(/\ARETR/),
                    'stale use must not issue RETR on session 2')

      pop2 = Net::POP3.new('127.0.0.1', server.port)
      begin
        pop2.start('user', 'pass')
        new_session_id = pop2.session_id
        assert_not_equal(origin_id, new_session_id)
        assert_equal(1, pop2.handshake_generation)

        current_mails = pop2.mails
        assert_equal([1, 2], current_mails.map(&:number))
        assert_equal('Z', clean_uid(current_mails[0].unique_id))
        assert_equal('W', clean_uid(current_mails[1].unique_id))

        pop2.rebind_mail(old_mail)
        assert_equal(2, old_mail.number)
        assert_equal(new_session_id, old_mail.session_id)
        assert_equal(origin_id, old_mail.origin_session_id)

        assert_equal("W-from-session-2\r\n", old_mail.pop)
        assert_equal("Z-from-session-2\r\n", current_mails[0].pop)

        log1 = server.command_logs[0]
        log2 = server.command_logs[1]
        assert_includes(log1, 'USER user')
        assert_includes(log1, 'PASS pass')
        assert_includes(log1, 'STAT')
        assert_includes(log1, 'LIST')
        assert_includes(log1, 'UIDL')
        assert_includes(log1, 'RETR 1')
        assert_includes(log1, 'QUIT')

        assert_includes(log2, 'LIST')
        assert_includes(log2, 'UIDL')
        assert_includes(log2, 'RETR 2')
        assert_includes(log2, 'RETR 1')
        assert(log2.index('RETR 2') < log2.index('RETR 1'),
               'old W reference reads position 2 before current Z reads 1')
        pop2.finish
      ensure
        pop2&.finish rescue nil
      end
    ensure
      pop1&.finish rescue nil
      server.stop
    end

    server.handler_threads.each { |thread| thread.join(5) }
    server.handler_threads.each { |thread| thread.value if thread.respond_to?(:value) }
  end

  # The poller pattern: one POP3 instance is finished after a network stall and
  # started again, so the held reference must recognize the new handshake and
  # rebind on the same owner object.
  def test_same_pop_instance_reconnect_rebinds_by_uid
    server = ScriptedPOP3Server.new([
      { greeting: 's1-ready',
        list: [[1, 12]], uidl: [[1, 'W']],
        retr: { 1 => "W-from-session-1\r\n" } },
      { greeting: 's2-ready',
        list: [[1, 10], [2, 12]], uidl: [[1, 'Z'], [2, 'W']],
        retr: { 1 => "Z-from-session-2\r\n", 2 => "W-from-session-2\r\n" } }
    ])

    pop = Net::POP3.new('127.0.0.1', server.port)
    begin
      pop.start('user', 'pass')
      old_mail = pop.mails.first
      assert_equal("W-from-session-1\r\n", old_mail.pop)
      assert_equal('W', clean_uid(old_mail.unique_id))
      origin_id = old_mail.origin_session_id
      pop.finish

      pop.start('user', 'pass')
      assert_not_equal(origin_id, pop.session_id)
      assert old_mail.stale?
      assert_equal(Net::POPMail::STALE_REFERENCE, old_mail.pop)

      pop.rebind(old_mail)
      assert_equal(2, old_mail.number)
      assert_equal('W', clean_uid(old_mail.uid))
      assert_equal(origin_id, old_mail.origin_session_id)
      assert_equal(pop.session_id, old_mail.session_id)
      assert old_mail.rebound?

      assert_equal("W-from-session-2\r\n", old_mail.pop)
      log2 = server.command_logs[1]
      assert_includes(log2, 'UIDL')
      assert_includes(log2, 'RETR 2')
      refute_includes(log2, 'RETR 1')
      pop.finish
    ensure
      pop&.finish rescue nil
      server.stop
    end

    server.handler_threads.each { |thread| thread.join(5) }
    server.handler_threads.each { |thread| thread.value if thread.respond_to?(:value) }
  end

  # A UID that no longer exists in the new list gives an explicit failure and
  # leaves the old reference unbound.
  def test_rebind_to_missing_uid_fails_explicitly
    old_wire = ScriptedWire.new(
      ['+OK s1', '+OK', '+OK'],
      [['1 W']], []
    )
    pop = Net::POP3.new('local-fixture.invalid')
    _pop, old_command = attach(pop, old_wire)
    old_mail = Net::POPMail.new(1, 1, pop, old_command)
    old_mail.uid = 'W'

    new_wire = ScriptedWire.new(
      ['+OK s2', '+OK'],
      [['1 Z']], []
    )
    _pop, _new_command = attach(pop, new_wire)

    assert_raise(Net::POPUIDRebindError) { old_mail.rebind_by_uid }
    assert_equal(1, old_mail.number)
    assert_equal(old_command.session_identity, old_mail.session_id)
    assert_includes(new_wire.writes, 'UIDL')
    refute_includes(new_wire.writes, 'RETR')
  end

  # Duplicate UIDs in the new listing are ambiguous and never trigger a read.
  def test_rebind_to_ambiguous_uid_fails_explicitly
    old_wire = ScriptedWire.new(['+OK s1'], [], [])
    pop = Net::POP3.new('local-fixture.invalid')
    _pop, old_command = attach(pop, old_wire)
    old_mail = Net::POPMail.new(1, 1, pop, old_command)
    old_mail.uid = 'W'

    new_wire = ScriptedWire.new(['+OK s2', '+OK'], [['1 W', '2 W']], [])
    _pop, _new_command = attach(pop, new_wire)

    assert_raise(Net::POPUIDRebindError) { old_mail.rebind_by_uid }
    refute_includes(new_wire.writes, 'RETR')
  end

  # Current-session objects keep the historical direct sequence-number usage.
  def test_current_session_mail_usage_is_unchanged
    wire = ScriptedWire.new(
      ['+OK greet', '+OK 1 msg', '+OK body'],
      [['1 5']],
      [['hello\r\n']]
    )
    pop = Net::POP3.new('local-fixture.invalid')
    _pop, command = attach(pop, wire)
    mail = Net::POPMail.new(1, 5, pop, command)

    refute mail.stale?
    assert mail.current?
    assert_equal('hello\r\n', mail.pop)
    assert_equal(['RETR 1'], wire.writes)

    wire2 = ScriptedWire.new(['+OK greet2', '+OK done'], [], [])
    _pop, command2 = attach(pop, wire2)
    current = Net::POPMail.new(1, 5, pop, command2)
    assert current.current?
    current.delete
    assert_equal(['DELE 1'], wire2.writes)
    assert current.deleted?
  end

  private

  # The stock multi-line UIDL reader can leave the transport's trailing CR on
  # the final field over a CRLF connection; compare UID tokens without it.
  def clean_uid(uid)
    uid.to_s.gsub(/[\r\n]+\z/, '')
  end

  # Minimal stateful scripted POP3 server on a loopback port.  Each accepted
  # connection gets one script hash and its own recorded command log.
  class ScriptedPOP3Server
    attr_reader :port, :command_logs, :handler_threads

    def initialize(sessions)
      @sessions = sessions
      @command_logs = sessions.map { |_script| [] }
      @handler_threads = []
      @server = TCPServer.new('127.0.0.1', 0)
      @port = @server.addr[1]
      @accept_thread = Thread.new { accept_loop }
    end

    def stop
      @accept_thread.kill rescue nil
      @server.close rescue nil
    end

    private

    def accept_loop
      index = 0
      while index < @sessions.size
        sock = @server.accept
        session_index = index
        index += 1
        thread = Thread.new(sock, session_index) do |client, idx|
          begin
            serve(client, @sessions[idx], @command_logs[idx])
          ensure
            client.close rescue nil
          end
        end
        @handler_threads << thread
      end
    rescue IOError
      # server closed during shutdown
    end

    def serve(sock, script, log)
      sock.write("+OK #{script[:greeting] || 'ready'}\r\n")
      while (line = sock.gets)
        command = line.chomp("\r\n")
        log << command
        case command
        when /\AUSER (.+)\z/
          sock.write("+OK\r\n")
        when /\APASS (.+)\z/
          if script[:password] && Regexp.last_match(1) != script[:password]
            sock.write("-ERR invalid password\r\n")
          else
            sock.write("+OK logged in\r\n")
          end
        when /\ASTAT\z/
          total = script[:list].sum { |_num, size| size }
          sock.write("+OK #{script[:list].size} #{total}\r\n")
        when /\ALIST\z/
          sock.write("+OK #{script[:list].size} messages\r\n")
          script[:list].each { |num, size| sock.write("#{num} #{size}\r\n") }
          sock.write(".\r\n")
        when /\AUIDL\z/
          sock.write("+OK\r\n")
          script[:uidl].each { |num, uid| sock.write("#{num} #{uid}\r\n") }
          sock.write(".\r\n")
        when /\ARETR (\d+)\z/
          number = Regexp.last_match(1).to_i
          body = script[:retr].fetch(number) do
            raise "scripted server has no RETR #{number} response"
          end
          sock.write("+OK #{body.bytesize} octets\r\n")
          sock.write(body)
          sock.write(".\r\n")
        when /\AQUIT\z/
          sock.write("+OK bye\r\n")
          break
        else
          sock.write("-ERR unrecognized command\r\n")
        end
      end
    end
  end
end
