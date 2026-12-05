# frozen_string_literal: true

# Reproducible walkthrough for the POP mailbox observation feature
# (GSB case critical-netpop-04 / netpop-04).
#
# It uses a small stateful protocol double instead of a real POP3 server:
#   ruby examples/pop_monitor_walkthrough.rb
#
# The script drives the exact scenario from the task:
#   * two messages, 20 + 40 = 60 bytes initially;
#   * the 20-byte message (#1) gets a DELE mark; the double then answers
#     fresh STAT/LIST with only the active 40-byte message (#2);
#   * the new snapshot view reports 1 active / 40 bytes while #1 stays
#     reachable as pending-deletion; the legacy mails/n_mails/n_bytes
#     caches keep their first-read 2/60 values;
#   * RSET clears the mark and the next observation explains why the count
#     recovers to 2/60;
#   * a second double stages inconsistent STAT/LIST counts and the snapshot
#     reports an explicit :mismatch status instead of merging;
#   * the double keeps a per-turn response version trace.

$LOAD_PATH.unshift(File.expand_path('../lib', __dir__))

require 'net/pop'
require 'json'

class WalkthroughDouble
  attr_reader :writes, :trace, :response_log
  attr_accessor :stat_override, :list_override

  def initialize(messages)
    @messages = messages
    @deleted = {}
    @incoming = []
    @list_queue = []
    @writes = []
    @trace = []
    @response_log = []
    @response_seq = 0
    @revision = 1
    @stat_override = nil
    @list_override = nil
    reply('+OK POP3 walkthrough double ready')
  end

  def mailbox_revision
    @revision
  end

  def readline
    line = @incoming.shift
    raise EOFError, 'missing reply' if line.nil?
    line
  end

  def writeline(command)
    @writes << command
    verb, *args = command.split(' ')
    dispatch(verb.upcase, args)
    @trace << { seq: @trace.size + 1, command: command, response: @incoming.last,
                ok: @incoming.last.start_with?('+OK'), revision: @revision }
  end

  def each_list_item
    (@list_queue.shift || []).each { |item| yield item }
  end

  def each_message_chunk
  end

  def closed?
    false
  end

  def close
  end

  private

  def active_rows
    @messages.reject { |number, _bytes| @deleted.key?(number) }
              .sort_by { |number, _bytes| number }
              .map { |number, bytes| [number, bytes] }
  end

  def dispatch(verb, args)
    case verb
    when 'STAT'
      count, bytes = @stat_override || active_rows.reduce([0, 0]) do |(count, total), (_number, size)|
        [count + 1, total + size]
      end
      reply("+OK #{count} #{bytes}")
    when 'LIST'
      rows = @list_override || active_rows
      reply('+OK listing follows')
      @list_queue << rows.map { |number, size| "#{number} #{size}" }
    when 'DELE'
      number = args.first.to_i
      @deleted[number] = true
      @revision += 1
      reply("+OK message #{number} marked deleted")
    when 'RSET'
      @deleted.clear
      @revision += 1
      reply('+OK RSET completed')
    when 'QUIT'
      reply('+OK bye')
    else
      reply("+OK #{verb} ok")
    end
  end

  def reply(line)
    @incoming << line
    @response_seq += 1
    @response_log << { seq: @response_seq, response: line, revision: @revision }
  end
end

def attach_pop(double)
  pop = Net::POP3.new('walkthrough.invalid')
  command = Net::POP3Command.new(double)
  pop.instance_variable_set(:@command, command)
  pop.instance_variable_set(:@socket, double)
  pop.instance_variable_set(:@started, true)
  [pop, command]
end

def check(condition, label)
  raise "CHECK FAILED: #{label}" unless condition
  puts "  PASS  #{label}"
end

def compact(snapshot)
  snapshot.to_h.slice(:sequence, :read_at, :message_version, :server_revision,
                      :status, :discrepancies, :totals, :note)
end

def main
  puts '== POP mailbox observation walkthrough (critical-netpop-04) =='

  double = WalkthroughDouble.new({ 1 => 20, 2 => 40 })
  pop, = attach_pop(double)
  t0 = Time.utc(2026, 12, 6, 1, 8, 0)
  t1 = Time.utc(2026, 12, 6, 1, 8, 10)
  t2 = Time.utc(2026, 12, 6, 1, 8, 20)

  puts "\n[1] New observation before any change (fresh STAT/LIST)."
  base = pop.observe(t0)
  puts JSON.generate(compact(base))
  check(base.consistent? && base.active_count == 2 && base.active_bytes == 60,
        'initial view is 2 messages / 60 bytes')
  check(base.message_version == 1 && base.server_revision == 1,
        'initial snapshot labeled message version 1 / server revision 1')

  puts "\n[2] Legacy first-use caches (mails / n_mails / n_bytes)."
  original = pop.mails
  check(original.map(&:number) == [1, 2] && original.map(&:length) == [20, 40],
        'original list reference holds #1=20 and #2=40')
  check(pop.n_mails == 2 && pop.n_bytes == 60,
        'legacy n_mails/n_bytes cache the first STAT as 2/60')

  puts "\n[3] Mark the 20-byte message (#1) for deletion."
  original.first.delete
  check(double.writes.include?('DELE 1'), 'double recorded the real DELE 1 exchange')
  check(original.first.deleted?, 'POPMail#deleted? reports the client mark')

  puts "\n[4] New observation after DELE: real server state plus pending item."
  after_delete = pop.observe(t1)
  puts JSON.generate(compact(after_delete))
  card_view = {
    count: after_delete.active_count,
    bytes: after_delete.active_bytes,
    active: after_delete.active_messages.map(&:number),
    marked: after_delete.pending_messages.map(&:number)
  }
  puts "GSB_NETPOP04_VIEW=#{JSON.generate(card_view)}"
  check(card_view == { count: 1, bytes: 40, active: [2], marked: [1] },
        'card expected view: active 1/40 ([2]), pending-deletion [1]')
  check(after_delete.message(1).bytes == 20 && after_delete.message(1).pending_deletion?,
        'the 20-byte item is still queryable as pending-deletion')
  check(after_delete.total_count == 2 && after_delete.total_bytes == 60,
        'full session picture totals 2/60 including the pending item')
  check(after_delete.message_version == 2 && after_delete.server_revision == 2,
        'post-DELE snapshot is message version 2 / server revision 2')
  check(pop.n_mails == 2 && pop.n_bytes == 60,
        'legacy n_mails/n_bytes caches remain the first-read 2/60')
  check(pop.mails.map(&:number) == [1, 2] && original.first.deleted?,
        'legacy mails cache and the held original reference stay valid')

  puts "\n[5] Confirmed RSET, then observe again."
  pop.reset
  check(double.writes.include?('RSET'), 'double recorded RSET')
  check(original.first.deleted? == false, 'legacy POPMail marks cleared by reset')
  after_rset = pop.observe(t2)
  recovery = after_rset.changes_from(after_delete)
  puts JSON.generate(compact(after_rset))
  puts "RECOVERY_DIFF=#{JSON.generate(recovery)}"
  check(after_rset.consistent? && after_rset.active_count == 2 && after_rset.active_bytes == 60,
        'after RSET the view recovers to 2/60')
  check(after_rset.pending_count == 0 && after_rset.active_messages.map(&:number) == [1, 2],
        'no pending-deletion rows remain; active numbers back to [1, 2]')
  check(recovery[:restored_numbers] == [1] && recovery[:reason] == :rset_cleared_deletion_marks,
        'diff explains recovery: #1 restored by confirmed RSET')
  check(after_rset.message_version == base.message_version,
        'restored content corresponds to the original message version 1')

  puts "\n[6] Side-by-side observation report (each row is its own read batch)."
  puts pop.format_observations

  puts "\n[7] Response-count mismatch gets its own status."
  bad_double = WalkthroughDouble.new({ 1 => 20, 2 => 40 })
  bad_double.stat_override = [2, 60]
  bad_double.list_override = [[1, 20]]
  bad_pop, = attach_pop(bad_double)
  mismatch = bad_pop.observe(Time.utc(2026, 12, 6, 1, 9, 0))
  puts JSON.generate(compact(mismatch))
  check(mismatch.mismatch?, 'snapshot status is :mismatch')
  codes = mismatch.discrepancies.map { |item| item[:code] }.sort
  check(codes == %w[stat_bytes_mismatch stat_count_mismatch],
        "discrepancies recorded explicitly: #{codes.inspect}")
  check(mismatch.stat_count == 2 && mismatch.list_rows.size == 1 && mismatch.active_bytes == 20,
        'raw STAT and LIST stay separate; row totals are not spliced onto STAT')

  puts "\n[8] Protocol double response-version trace."
  puts "commands: #{double.trace.map { |entry| entry[:command] }.inspect}"
  puts "response versions: #{double.response_log.map { |entry| entry[:seq] }.inspect}"
  puts "state revisions per response: #{double.response_log.map { |entry| entry[:revision] }.inspect}"
  check(double.response_log.map { |entry| entry[:seq] } == (1..double.response_log.size).to_a,
        'response versions are sequential per turn')

  puts "\nWALKTHROUGH_OK"
end

main if __FILE__ == $PROGRAM_NAME
