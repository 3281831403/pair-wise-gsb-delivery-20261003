# frozen_string_literal: true

# Regression/spec tests for the versioned mailbox observation layer added to
# Net::POP3 (case critical-netpop-04).  Everything runs against an
# in-process stateful protocol double: no TCP server and no external
# services are needed.  The double keeps mailbox state, applies DELE/RSET
# semantics and stamps every response with a per-turn version trace.

$LOAD_PATH.unshift(File.expand_path('../../../lib', __dir__))

require 'net/pop'
require 'test/unit'
require 'json'

class StatefulPOPDouble
  attr_reader :writes, :trace, :response_log, :listings_served, :chunks_served
  attr_accessor :stat_override, :list_override

  def initialize(messages = nil)
    messages ||= {
      1 => { bytes: 20, body: 'A' * 20 },
      2 => { bytes: 40, body: 'B' * 40 }
    }
    @messages = messages.transform_values do |message|
      message.is_a?(Hash) ? message : { bytes: message }
    end
    @deleted = {}
    @incoming = []
    @list_queue = []
    @chunk_queue = []
    @writes = []
    @trace = []
    @response_log = []
    @listings_served = 0
    @chunks_served = []
    @response_seq = 0
    @revision = 1
    @closed = false
    @stat_override = nil
    @list_override = nil
    enqueue_response('+OK POP3 stateful double ready')
  end

  # Monotonic mailbox-state revision, exposed to snapshots via duck typing.
  def mailbox_revision
    @revision
  end
  alias revision mailbox_revision

  def readline
    line = @incoming.shift
    raise EOFError, 'stateful double: missing reply' if line.nil?
    raise line if line.is_a?(Exception)
    line
  end

  def writeline(command)
    @writes << command
    verb, *args = command.split(' ')
    dispatch(verb.to_s.upcase, args)
    record_trace(command, @incoming.last)
  end

  def each_list_item
    items = @list_queue.shift || []
    @listings_served += 1
    items.each { |item| yield item }
  end

  def each_message_chunk
    until @chunk_queue.empty?
      chunk = @chunk_queue.shift
      @chunks_served << chunk
      yield chunk
    end
  end

  def closed?
    @closed
  end

  def close
    @closed = true
  end

  private

  def active_rows
    @messages
      .reject { |number, _message| @deleted.key?(number) }
      .sort_by { |number, _message| number }
      .map { |number, message| [number, message[:bytes]] }
  end

  def dispatch(verb, args)
    case verb
    when 'USER', 'PASS', 'APOP', 'NOOP'
      enqueue_response('+OK ok')
    when 'STAT'
      count, bytes = @stat_override || stat_pair
      enqueue_response("+OK #{count} #{bytes}")
    when 'LIST'
      rows = @list_override || active_rows
      enqueue_response('+OK listing follows')
      @list_queue << rows.map { |number, size| "#{number} #{size}" }
    when 'DELE'
      number = args.first.to_i
      if @messages.key?(number) && !@deleted.key?(number)
        @deleted[number] = true
        @revision += 1
        enqueue_response("+OK message #{number} marked deleted")
      elsif @deleted.key?(number)
        enqueue_response("-ERR message #{number} already marked")
      else
        enqueue_response("-ERR no such message #{number}")
      end
    when 'RSET'
      if @deleted.any?
        @deleted.clear
        @revision += 1
      end
      enqueue_response('+OK RSET completed')
    when 'RETR'
      number = args.first.to_i
      message = @messages[number]
      if message && !@deleted.key?(number)
        body = message[:body] || ('m' * message[:bytes])
        enqueue_response("+OK #{body.bytesize} octets")
        @chunk_queue << body
      else
        enqueue_response("-ERR no such message #{number}")
      end
    when 'UIDL'
      enqueue_response('+OK uidl follows')
      @list_queue << @messages.keys.sort.map { |number| "#{number} uid-#{number}" }
    when 'QUIT'
      enqueue_response('+OK bye')
      @closed = true
    else
      enqueue_response("-ERR unknown command #{verb}")
    end
  end

  def stat_pair
    rows = active_rows
    [rows.size, rows.sum(0) { |_number, bytes| bytes }]
  end

  def enqueue_response(line)
    @incoming << line
    @response_seq += 1
    @response_log << { seq: @response_seq, response: line, revision: @revision }
    line
  end

  def record_trace(command, response)
    @trace << {
      seq: @trace.size + 1,
      command: command,
      response: response,
      ok: response.start_with?('+OK'),
      revision: @revision
    }
  end
end

# Queue-based scripted double identical in shape to the probe fixture in
# probes/netpop-04/netpop-04.rb, plus per-turn response version logging.
class ScriptedPOPDouble
  attr_reader :writes, :response_log

  def initialize(lines, parts = [], listings = [])
    @lines = lines.dup
    @parts = parts.dup
    @listings = listings.dup
    @writes = []
    @consumed = []
    @response_log = []
    @response_seq = 0
    @closed = false
  end

  def readline
    line = @lines.shift
    raise line if line.is_a?(Exception)
    raise EOFError, 'missing reply' unless line
    @response_seq += 1
    @response_log << { seq: @response_seq, response: line }
    line
  end

  def each_message_chunk
    until @parts.empty?
      piece = @parts.shift
      @consumed << piece
      yield piece
    end
  end

  def each_list_item
    Array(@listings.shift).each { |item| yield item }
  end

  def writeline(line)
    @writes << line
  end

  def closed?
    @closed
  end

  def close
    @closed = true
  end
end

class TestPOPMonitor < Test::Unit::TestCase
  def attach(double)
    pop = Net::POP3.new('monitor-fixture.invalid')
    command = Net::POP3Command.new(double)
    pop.instance_variable_set(:@command, command)
    pop.instance_variable_set(:@socket, double)
    pop.instance_variable_set(:@started, true)
    [pop, command]
  end

  def test_full_session_view_initial_dele_and_rset_recovery
    double = StatefulPOPDouble.new
    pop, = attach(double)
    t0 = Time.utc(2026, 12, 6, 1, 8, 0)
    t1 = Time.utc(2026, 12, 6, 1, 8, 10)
    t2 = Time.utc(2026, 12, 6, 1, 8, 20)

    base = pop.observe(t0)
    assert_equal 1, base.sequence
    assert_equal t0, base.read_at
    assert_equal :consistent, base.status
    assert_equal 2, base.active_count
    assert_equal 60, base.active_bytes
    assert_equal [1, 2], base.active_messages.map(&:number)
    assert_equal 1, base.message_version
    assert_equal 1, base.server_revision

    # Legacy first-use caches are populated exactly as before.
    original = pop.mails
    assert_equal [1, 2], original.map(&:number)
    assert_equal [20, 40], original.map(&:length)
    assert_equal 2, pop.n_mails
    assert_equal 60, pop.n_bytes

    # Mark the 20-byte message (#1) for deletion.
    original.first.delete
    assert_includes double.writes, 'DELE 1'
    assert_true original.first.deleted?

    # The legacy caches and the held original reference keep their first-read
    # values; they are not refreshed or replaced.
    assert_equal 2, pop.n_mails
    assert_equal 60, pop.n_bytes
    assert_equal [1, 2], pop.mails.map(&:number)
    assert_equal 20, original.first.length
    assert_true original.first.deleted?

    snapshot = pop.observe(t1)
    assert_equal 2, snapshot.sequence
    assert_equal t1, snapshot.read_at
    assert_equal :consistent, snapshot.status
    assert_empty snapshot.discrepancies

    # Real server state after DELE: only the 40-byte message is active.
    assert_equal 1, snapshot.active_count
    assert_equal 40, snapshot.active_bytes
    assert_equal [2], snapshot.active_messages.map(&:number)
    assert_equal [40], snapshot.active_messages.map(&:bytes)

    # The 20-byte item remains reachable as a pending-commit row.
    pending = snapshot.pending_messages
    assert_equal 1, pending.size
    deleted_row = pending.first
    assert_equal 1, deleted_row.number
    assert_equal 20, deleted_row.bytes
    assert_equal :pending_deletion, deleted_row.state
    assert_true deleted_row.pending_deletion?
    assert_true deleted_row.mark_confirmed
    assert_equal :session_deletion_ledger, deleted_row.provenance
    assert_equal deleted_row, snapshot.message(1)
    assert_equal 20, snapshot.pending_bytes

    # The full session picture still accounts for both messages / 60 bytes.
    assert_equal 2, snapshot.total_count
    assert_equal 60, snapshot.total_bytes

    # Version labels: the post-DELE server content is a new message version
    # and the double's state revision advanced to 2.
    assert_equal 2, snapshot.message_version
    assert_equal 2, snapshot.server_revision
    assert_equal 'STAT 1 40|LIST 2:40', snapshot.message_key

    # The snapshot's totals are independently recomputable from its rows.
    recomputed = Net::MailboxSnapshot.recompute_totals(
      snapshot.messages.map { |row| [row.number, row.bytes, row.state] }
    )
    assert_equal({
      active_count: 1,
      active_bytes: 40,
      pending_deletion_count: 1,
      pending_deletion_bytes: 20,
      total_count: 2,
      total_bytes: 60
    }, recomputed)
    assert_equal recomputed[:active_bytes], snapshot.active_bytes

    # Command trace for this batch records the actual STAT/LIST exchanges.
    assert_equal %w[STAT LIST], snapshot.command_trace.map { |entry| entry[:command] }
    assert_equal snapshot.command_trace.map { |entry| entry[:seq] },
                 snapshot.command_trace.map { |entry| entry[:seq] }.uniq
    assert_true snapshot.command_trace.all? { |entry| entry[:ok] }

    # RSET clears the session mask; the next observation explains recovery.
    pop.reset
    assert_includes double.writes, 'RSET'
    assert_false original.first.deleted?

    recovered = pop.observe(t2)
    assert_equal 3, recovered.sequence
    assert_equal t2, recovered.read_at
    assert_equal :consistent, recovered.status
    assert_equal 2, recovered.active_count
    assert_equal 60, recovered.active_bytes
    assert_empty recovered.pending_messages
    assert_equal [1, 2], recovered.active_messages.map(&:number)

    # The restored content is the same message-set version as the initial
    # observation even though the observation sequence and server revision
    # moved on.
    assert_equal base.message_version, recovered.message_version
    assert_equal 3, recovered.server_revision
    assert_equal 'RSET cleared deletion marks; server view restored', recovered.note

    change = recovered.changes_from(snapshot)
    assert_equal [1], change[:restored_numbers]
    assert_empty change[:newly_pending_numbers]
    assert_equal({ before: 1, after: 2 }, change[:active_count])
    assert_equal :rset_cleared_deletion_marks, change[:reason]

    earlier_change = snapshot.changes_from(base)
    assert_equal [1], earlier_change[:newly_pending_numbers]
    assert_equal :dele_marked_messages, earlier_change[:reason]

    # History is retained as three independent read batches.
    assert_equal [1, 2, 3], pop.observations.map(&:sequence)
    table = pop.observation_table
    assert_equal 3, table.size
    assert_equal 1, table[1][:active_count]
    assert_equal 40, table[1][:active_bytes]
    assert_equal 1, table[1][:pending_count]
    assert_equal 20, table[1][:pending_bytes]
    assert_equal 2, table[2][:active_count]
    assert_equal 60, table[2][:active_bytes]

    report = pop.format_observations
    assert_includes report, 'seq'
    assert_includes report, 'RSET'
    assert_includes report, 'consistent'
    assert_includes report, 'RSET cleared deletion marks; server view restored'

    # The double leaves a per-turn response version trace.
    assert_equal (1..double.response_log.size).to_a,
                 double.response_log.map { |entry| entry[:seq] }
    revisions = double.response_log.map { |entry| entry[:revision] }
    assert_equal [1, 1, 1, 1, 1, 2, 2, 2, 3, 3, 3], revisions
    assert_equal ['STAT', 'LIST', 'STAT', 'LIST', 'DELE 1', 'STAT', 'LIST', 'RSET', 'STAT', 'LIST'],
                 double.trace.map { |entry| entry[:command] }
    assert_equal [1, 1, 1, 1, 2, 2, 2, 3, 3, 3], double.trace.map { |entry| entry[:revision] }
  end

  def test_clock_accessor_stamps_observations
    double = StatefulPOPDouble.new
    pop, = attach(double)
    frozen = Time.utc(2026, 12, 6, 2, 0, 0)
    pop.observation_clock = -> { frozen }
    snapshot = pop.observe
    assert_equal frozen, snapshot.read_at
    assert_equal '2026-12-06T02:00:00.000Z', snapshot.to_h[:read_at]
  end

  def test_scripted_probe_fixture_yields_card_expected_view
    # Exact reply/listing staging of probes/netpop-04/netpop-04.rb.
    replies = ['+OK one', '+OK 2 60', '+OK list', '+OK deletion', '+OK 1 40', '+OK list 2']
    socket = ScriptedPOPDouble.new(replies, [], [['1 20', '2 40'], ['2 40']])
    pop, = attach(socket)

    original = pop.mails
    original.first.delete

    snapshot = pop.observe

    # The card's expected observable, expressed through the new view.
    assert_equal :consistent, snapshot.status
    assert_equal 1, snapshot.active_count
    assert_equal 40, snapshot.active_bytes
    assert_equal [2], snapshot.active_messages.map(&:number)
    assert_equal [1], snapshot.pending_messages.map(&:number)
    assert_equal 20, snapshot.pending_messages.first.bytes
    assert_true snapshot.pending_messages.first.mark_confirmed

    # Old caches and the original list reference remain valid first-read
    # values (the probe's baseline contradiction is deliberately preserved
    # on the legacy accessors).
    assert_equal 2, pop.n_mails
    assert_equal 60, pop.n_bytes
    assert_equal [1, 2], pop.mails.map(&:number)
    assert_true original.first.deleted?
    assert_equal ['STAT', 'LIST', 'DELE 1', 'STAT', 'LIST'], socket.writes
    assert_equal 6, socket.response_log.size
  end

  def test_legacy_accessors_keep_first_read_behavior
    replies = ['+OK one', '+OK 2 60', '+OK list', '+OK deletion', '+OK 1 40', '+OK list 2']
    socket = ScriptedPOPDouble.new(replies, [], [['1 20', '2 40'], ['2 40']])
    pop, = attach(socket)

    original = pop.mails
    original.first.delete
    current = pop.mails

    # Lock the pre-existing cache semantics: the legacy API still reports
    # the first-read batch and the cached list with the client mark.
    assert_equal({ count: 2, bytes: 60, active: [1, 2], marked: [1] }, {
      count: pop.n_mails,
      bytes: pop.n_bytes,
      active: current.map(&:number),
      marked: current.select(&:deleted?).map(&:number)
    })
    assert_equal ['STAT', 'LIST', 'DELE 1'], socket.writes
  end

  def test_stat_list_mismatch_gets_explicit_status
    double = StatefulPOPDouble.new
    double.stat_override = [1, 40]
    double.list_override = [[1, 20], [2, 40]]
    pop, = attach(double)

    snapshot = pop.observe

    assert_equal :mismatch, snapshot.status
    assert_true snapshot.mismatch?
    codes = snapshot.discrepancies.map { |item| item[:code] }
    assert_includes codes, 'stat_count_mismatch'
    assert_includes codes, 'stat_bytes_mismatch'
    count_finding = snapshot.discrepancies.find { |item| item[:code] == 'stat_count_mismatch' }
    assert_equal 1, count_finding[:stat_count]
    assert_equal 2, count_finding[:list_count]
    bytes_finding = snapshot.discrepancies.find { |item| item[:code] == 'stat_bytes_mismatch' }
    assert_equal 40, bytes_finding[:stat_bytes]
    assert_equal 60, bytes_finding[:list_bytes]

    # The snapshot keeps both raw sides and its row-derived totals instead
    # of inventing a reconciled table.
    assert_equal [1, 40], [snapshot.stat_count, snapshot.stat_bytes]
    assert_equal [[1, 20], [2, 40]], snapshot.list_rows
    assert_equal 2, snapshot.active_count
    assert_equal 60, snapshot.active_bytes
    assert_equal 'mismatch', snapshot.to_h[:status]
    assert_equal 2, snapshot.to_h[:discrepancies].size

    # A later, agreeing observation is stored separately and renders its
    # own consistent row; history is not retroactively rewritten.
    double.stat_override = nil
    double.list_override = nil
    recovered = pop.observe
    assert_equal :consistent, recovered.status
    assert_equal 2, recovered.active_count
    assert_equal 60, recovered.active_bytes
    assert_equal [:mismatch, :consistent], pop.observations.map(&:status)
    rows = Net::MailboxSnapshot.table(pop.observations)
    assert_equal 'mismatch', rows[0][:status]
    assert_equal 'consistent', rows[1][:status]
    assert_includes rows[0][:note], 'stat_count_mismatch'
  end

  def test_failed_dele_does_not_record_pending_mark
    socket = ScriptedPOPDouble.new(['+OK ready', '-ERR no such message'])
    pop, command = attach(socket)
    mail = Net::POPMail.new(9, 12, pop, command)

    assert_raise Net::POPError do
      mail.delete
    end
    assert_empty pop.instance_variable_get(:@deletion_marks)
    assert_empty pop.session_events
    assert_equal ['DELE 9'], socket.writes
  end

  def test_latched_critical_does_not_fake_rset_confirmation
    socket = ScriptedPOPDouble.new(['+OK ready'])
    pop, command = attach(socket)
    command.instance_variable_set(:@error_occurred, true)
    pop.instance_variable_get(:@deletion_marks)[1] = {
      number: 1, bytes: 20, confirmed: true
    }

    error = assert_raise Net::POPBadResponse do
      pop.reset
    end
    assert_kind_of Net::POPError, error

    # The dummy critical response sends nothing; no RSET hit the wire and
    # the ledger is not cleared on an unconfirmed reset.
    assert_empty socket.writes
    events = pop.session_events
    assert_equal :rset, events.last[:type]
    assert_false events.last[:confirmed]
    assert_equal 1, pop.instance_variable_get(:@deletion_marks).size
  end

  def test_snapshot_to_h_is_json_serializable
    double = StatefulPOPDouble.new
    pop, = attach(double)
    pop.mails.first.delete
    snapshot = pop.observe
    json = JSON.generate(snapshot.to_h)
    parsed = JSON.parse(json)
    assert_equal 1, parsed['totals']['active_count']
    assert_equal 40, parsed['totals']['active_bytes']
    assert_equal 1, parsed['totals']['pending_deletion_count']
    assert_equal 20, parsed['totals']['pending_deletion_bytes']
    assert_equal 'consistent', parsed['status']
  end
end
