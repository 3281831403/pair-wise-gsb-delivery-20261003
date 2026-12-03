# frozen_string_literal: true

# Reproduction of the GSB acceptance case critical-sidekiq-02 for
# "transactional bulk push with pre-allocated identities and bounded segments".
#
# It needs no ActiveRecord and no live Redis: a small local-commit coordinator
# drives outer transactions and inner savepoints, and a Redis double records
# published payloads and scripts one lost acknowledgement.
#
# The scenario from the task prompt is exercised end to end:
#
#   * two batches start inside one transaction; the first batch's
#     pre-allocated valid JIDs are written into the same business record;
#   * the first attempt rolls back -> zero enqueue and the allocation epoch is
#     discarded, staying distinct from published JIDs;
#   * the second attempt commits -> segment 1 keeps its JIDs, the segment that
#     loses its first acknowledgement is retried once and delivery resumes at
#     that unacknowledged segment only;
#   * an inner savepoint rollback withdraws its batch; delivery happens only
#     at the outer commit and the withdrawn data never reaches the queue.
#
# Run:
#   F:/Tools/Ruby40-x64/bin/ruby.exe -Ilib test/transactional_bulk_scenario.rb

$LOAD_PATH.unshift(File.expand_path("../lib", __dir__)) unless $LOAD_PATH.include?(File.expand_path("../lib", __dir__))

require "json"
require "sidekiq"
require "sidekiq/transaction_aware_client"

class ScenarioJob
  include Sidekiq::Job

  def perform(*_args)
  end
end

class ScenarioPublishError < StandardError; end

# Redis double: records successfully published payloads and can script a
# single lost acknowledgement (raise before recording) for the segment that
# contains +fail_marker+.
class RedisStub
  attr_reader :published, :queues, :attempts_by_segment, :failed_keys

  def initialize(fail_marker: nil)
    @published = []
    @queues = Hash.new { |hash, queue| hash[queue] = [] }
    @attempts_by_segment = Hash.new(0)
    @failed_keys = []
    @fail_marker = fail_marker
  end

  def publish!(payloads)
    key = segment_key(payloads)
    @attempts_by_segment[key] += 1

    if @fail_marker &&
       payloads.any? { |payload| payload["args"].is_a?(Array) && payload["args"].include?(@fail_marker) } &&
       @attempts_by_segment[key] == 1
      @failed_keys << key
      raise ScenarioPublishError, "simulated lost acknowledgement for segment #{key[0, 12]}"
    end

    payloads.each do |payload|
      @published << payload
      @queues[payload["queue"]] << payload
    end
    payloads.map { |payload| payload["jid"] }
  end

  def arg_markers
    @published.map { |payload| payload["args"].first }
  end

  def published_jids
    @published.map { |payload| payload["jid"] }
  end

  private

  def segment_key(payloads)
    payloads.map { |payload| payload["jid"] }.join("|")
  end
end

# Local commit: an outer transaction frame with nested savepoints plus a
# transactional business-record log.  The coordinator is the same frame ledger
# the production client enlists in when one is installed.
class LocalCommit
  Rollback = Class.new(StandardError)

  attr_reader :coord, :records, :committed_records

  def initialize
    @coord = Sidekiq::TransactionalBulk::Coordinator.new
    Sidekiq::TransactionalBulk::Coordinator.install(@coord)
    @records = []
    @committed_records = []
  end

  def transaction
    frame = @coord.begin_frame(kind: :outer, name: "outer")
    yield self, frame
    @committed_records.concat(@records)
    @records.clear
    @coord.commit_outer!(frame)
    {committed: true}
  rescue Rollback
    @coord.rollback_frame!(frame)
    @records.clear
    {committed: false}
  end

  def record!(entry)
    @records << entry
    entry
  end

  def rollback!
    raise Rollback
  end
end

# A local transaction implemented purely through the after-commit backend
# injection point (the shape used by the shipped probe and by real
# ActiveRecord/AfterCommitEverywhere integration).
class BackendTransaction
  def initialize
    @callbacks = []
  end

  def backend
    ->(&block) { @callbacks << block }
  end

  def commit!
    @callbacks.each(&:call)
  end

  def rollback!
    @callbacks.clear
  end
end

class ScenarioRunner
  def initialize
    @checks = 0
    @failures = []
  end

  def run
    rollback_observation = run_rollback_attempt
    commit_observation = run_commit_attempt
    savepoint_observation = run_savepoint_attempt
    backend_observation = run_backend_path
    bounded_observation = run_bounded_preparation
    probe_observation = run_official_probe_double
    direct_observation = run_direct_bulk_regression
    prepared_observation = run_push_prepared

    observation = {
      rollback: rollback_observation,
      commit: commit_observation,
      savepoint: savepoint_observation,
      backend_path: backend_observation,
      bounded_preparation: bounded_observation,
      probe_double: probe_observation,
      direct_bulk: direct_observation,
      push_prepared: prepared_observation
    }
    puts "SCENARIO_OBSERVATION=#{JSON.generate(observation)}"

    puts "GSB_DIFFICULTY_CASE=#{JSON.generate(variant: "agent-local-repro",
                                                case_id: "critical-sidekiq-02",
                                                outcome: @failures.empty? ? "pass" : "fail",
                                                observed: JSON.generate(observation),
                                                verified_basic_case: true)}"

    if @failures.empty?
      puts "GSB_SCENARIO_RESULT=pass (#{@checks} checks)"
      0
    else
      puts "GSB_SCENARIO_RESULT=fail (#{@failures.size} failed: #{@failures.join('; ')})"
      1
    end
  end

  private

  def check(condition, label)
    @checks += 1
    if condition
      puts "  ok - #{label}"
    else
      @failures << label
      puts "  FAIL - #{label}"
    end
  end

  # A TransactionAwareClient whose underlying client is real (shared
  # normalization/middleware/JID logic) but whose segment publish is routed to
  # the Redis double via the new #push_prepared entry point.
  def build_client(redis, backend: nil)
    outer = Sidekiq::TransactionAwareClient.allocate
    core = Sidekiq::Client.new(pool: Object.new)
    core.define_singleton_method(:push_prepared) do |payloads|
      redis.publish!(payloads)
    end
    outer.instance_variable_set(:@redis_client, core)
    outer.instance_variable_set(:@transaction_backend, backend || ->(&block) { block.call })
    outer
  end

  def batch1_items
    {"class" => ScenarioJob, "args" => [["first-1"], ["first-2"], ["first-3"]]}
  end

  def batch2_items
    {"class" => ScenarioJob, "args" => [["second-1"], ["second-2"]]}
  end

  # First attempt: two batches plus the business record carrying batch 1's
  # pre-allocated JIDs all roll back.
  def run_rollback_attempt
    puts "\n[1] rollback attempt"
    redis = RedisStub.new
    client = build_client(redis)
    tx = LocalCommit.new

    batch1 = nil
    batch2 = nil
    enqueued_during_tx = nil
    outcome = tx.transaction do |transaction, _frame|
      batch1 = client.push_bulk(batch1_items, segment_size: 2)
      transaction.record!(name: "business-order", batch: "first", job_jids: batch1.dup)
      batch2 = client.push_bulk(batch2_items, segment_size: 2)
      enqueued_during_tx = redis.published.size
      transaction.rollback!
    end

    check(outcome[:committed] == false, "rollback attempt is not committed")
    check(enqueued_during_tx == 0, "no job is visible while the transaction is open")
    check(redis.published.empty?, "rollback has no enqueue effect (Redis double empty)")
    check(tx.committed_records.empty?, "the business record with pre-allocated IDs is rolled back")
    check(tx.coord.batches.empty?, "rolled-back batches are removed from the coordinator journal")
    check(batch1.size == 3 && batch1.all? { |jid| jid.is_a?(String) && jid.match?(/\A[0-9a-f]{24}\z/) },
          "first batch returned three valid pre-allocated JIDs")
    check(batch2.size == 2, "second batch returned two pre-allocated JIDs")

    @rollback_jids = batch1 + batch2

    {committed: false, enqueued: redis.published.size, allocated_jids: @rollback_jids,
     business_records: tx.committed_records.size, coordinator_batches: tx.coord.batches.size}
  end

  # Second attempt: commit; the segment containing first-3 loses its first
  # acknowledgement and is retried exactly once.
  def run_commit_attempt
    puts "\n[2] commit attempt with one segment retry"
    redis = RedisStub.new(fail_marker: "first-3")
    client = build_client(redis)
    tx = LocalCommit.new

    batch1 = nil
    batch2 = nil
    business_record = nil
    enqueued_during_tx = nil
    outcome = tx.transaction do |transaction, _frame|
      batch1 = client.push_bulk(batch1_items, segment_size: 2)
      business_record = transaction.record!(name: "business-order", batch: "first", job_jids: batch1.dup)
      batch2 = client.push_bulk(batch2_items, segment_size: 2)
      enqueued_during_tx = redis.published.size
    end

    expected_markers = %w[first-1 first-2 first-3 second-1 second-2]
    check(outcome[:committed] == true, "commit attempt is committed")
    check(enqueued_during_tx == 0, "delivery is deferred until the outer commit")
    check(redis.arg_markers == expected_markers, "all five jobs are published once in segment order")
    check(redis.published_jids == (batch1 + batch2),
          "published JIDs are exactly the pre-allocated JIDs (no regeneration after commit)")
    check(business_record[:job_jids] == batch1,
          "the first batch pre-allocated IDs were saved in the same business record")
    check(redis.published_jids.first(3) == business_record[:job_jids],
          "business record IDs match the committed first segment identities")
    check(redis.failed_keys.size == 1, "exactly one segment experienced a lost acknowledgement")
    check((batch1 + batch2).none? { |jid| @rollback_jids.include?(jid) },
          "committed JIDs are distinct from the rolled-back allocation epoch")

    attempts = redis.attempts_by_segment.values
    check(attempts == [1, 2, 1],
          "segment attempt counts are [1, 2, 1] (retry only on the unacknowledged segment): #{attempts.inspect}")
    check(redis.published.size == 5, "the retry did not duplicate any job")

    segment_states = tx.coord.batches.flat_map { |batch| batch.receipt.segment_states }
    check(segment_states.all? { |_seq, state, _attempts| state == :acknowledged },
          "every segment ends acknowledged with a receipt")

    {committed: true, published_markers: redis.arg_markers, published_jids: redis.published_jids,
     business_record_jids: business_record[:job_jids], segment_attempt_counts: attempts,
     failed_segments: redis.failed_keys.size, segment_states: segment_states}
  end

  # Inner savepoint rollback: its batch is withdrawn; only the outer batch is
  # delivered at outer commit.
  def run_savepoint_attempt
    puts "\n[3] inner savepoint rollback"
    redis = RedisStub.new
    client = build_client(redis)
    coord = Sidekiq::TransactionalBulk::Coordinator.new
    Sidekiq::TransactionalBulk::Coordinator.install(coord)

    outer = coord.begin_frame(kind: :outer, name: "outer")
    savepoint = coord.begin_frame(kind: :savepoint, name: "inner")
    inner_jids = client.push_bulk(
      {"class" => ScenarioJob, "args" => [["inner-1"], ["inner-2"]]}, segment_size: 1
    )
    coord.rollback_frame!(savepoint)

    check(coord.batches.none? { |batch| batch.jids == inner_jids },
          "savepoint rollback removes the inner batch from the journal")

    survivor_jids = client.push_bulk(
      {"class" => ScenarioJob, "args" => [["outer-1"]]}, segment_size: 1
    )
    survivor_batch = coord.batches.last

    check(redis.published.empty?, "nothing is delivered before the outer commit")
    coord.commit_outer!(outer)

    check(redis.arg_markers == ["outer-1"],
          "only data that survived the savepoint enters this delivery round")
    check(redis.published_jids == survivor_jids, "the outer batch keeps its pre-allocated JID")
    check(redis.published_jids.none? { |jid| inner_jids.include?(jid) },
          "inner rolled-back JIDs are not published")
    check(coord.batches.map(&:id) == [survivor_batch.id],
          "the journal retains only the committed outer batch")

    {delivered_markers: redis.arg_markers, inner_jids: inner_jids, survivor_jids: survivor_jids}
  end

  # The production-shaped backend injection (no coordinator) also gives
  # rollback-no-effect and commit-with-resume semantics.
  def run_backend_path
    puts "\n[4] after-commit backend injection path"
    Sidekiq::TransactionalBulk::Coordinator.reset

    rollback_redis = RedisStub.new
    rollback_tx = BackendTransaction.new
    rollback_client = build_client(rollback_redis, backend: rollback_tx.backend)
      rollback_ids = rollback_client.push_bulk(batch1_items, segment_size: 2)
    check(rollback_redis.published.empty?, "backend path: nothing published before commit")
    rollback_tx.rollback!
    check(rollback_redis.published.empty?, "backend path: discarded callbacks publish nothing")
    check(rollback_ids.size == 3 && rollback_ids.all? { |jid| jid.match?(/\A[0-9a-f]{24}\z/) },
          "backend path: pre-allocated JIDs are returned during the transaction")

    commit_redis = RedisStub.new(fail_marker: "first-3")
    commit_tx = BackendTransaction.new
    commit_client = build_client(commit_redis, backend: commit_tx.backend)
    ids = commit_client.push_bulk(batch1_items, segment_size: 2)
      ids2 = commit_client.push_bulk(batch2_items, segment_size: 2)
    commit_tx.commit!

    check(commit_redis.arg_markers == %w[first-1 first-2 first-3 second-1 second-2],
          "backend path: commit delivers all segments in order")
      check(commit_redis.published_jids == (ids + ids2),
          "backend path: JIDs stay bound to the pre-allocated identities")
    check(commit_redis.attempts_by_segment.values == [1, 2, 1],
          "backend path: retry only the unacknowledged segment")

    {rollback_enqueued: rollback_redis.published.size,
     commit_markers: commit_redis.arg_markers,
     attempt_counts: commit_redis.attempts_by_segment.values}
  end

  # Segmentation is bounded and enumerable input is consumed without
  # materializing the whole list.
  def run_bounded_preparation
    puts "\n[5] bounded segmented preparation"
    client = Sidekiq::Client.new(pool: Object.new)
    batch = Sidekiq::TransactionalBulk::Batch.prepare(
      {"class" => ScenarioJob, "args" => (1..7).map { |index| ["job-#{index}"] }},
      publisher: client, segment_size: 2, max_retries: 0
    )
    sizes = batch.segments.map { |segment| segment.jids.size }
    check(batch.segments.size == 4, "7 jobs with segment_size 2 produce 4 segments")
    check(sizes == [2, 2, 2, 1], "every segment is bounded by the cap: #{sizes.inspect}")
    check(batch.jids.size == 7 && batch.jids.uniq.size == 7, "each job gets one unique pre-allocated JID")
    check(batch.segments.all? { |segment| segment.jids.size <= 2 }, "no segment exceeds the cap")

    enumerator = Enumerator.new do |yielder|
      5.times { |index| yielder << ["enum-#{index}"] }
    end
    streaming = Sidekiq::TransactionalBulk::Batch.prepare(
      {"class" => ScenarioJob, "args" => enumerator},
      publisher: client, segment_size: 2, max_retries: 0
    )
    check(streaming.segments.map { |segment| segment.jids.size } == [2, 2, 1],
          "enumerable input is segmented without materializing the whole list")

    {segment_sizes: sizes, jid_count: batch.jids.size,
     streaming_sizes: streaming.segments.map { |segment| segment.jids.size }}
  end

  # The exact collaborator shape of the shipped probe
  # (probes/sidekiq-02/sidekiq-02.rb): a bare publisher double implementing
  # only #push_bulk and a backend that only captures the commit callback.
  def run_official_probe_double
    puts "\n[6] shipped probe double contract"
    Sidekiq::TransactionalBulk::Coordinator.reset
    store = []
    captured = []
    core = Object.new
    core.define_singleton_method(:push_bulk) { |items| store.concat(items["args"]); ["jid"] }
    outer = Sidekiq::TransactionAwareClient.allocate
    outer.instance_variable_set(:@redis_client, core)
    outer.instance_variable_set(:@transaction_backend, ->(&block) { captured << block })

    ids = outer.push_bulk({"args" => [["first"]]})
    check(store == [], "probe double: underlying push_bulk is not called during the transaction")
    check(captured.size == 1, "probe double: exactly one commit callback is registered")
    check(ids.is_a?(Array) && ids.size == 1 && ids.first.is_a?(String) && ids.first.match?(/\A[0-9a-f]{24}\z/),
          "probe double: push_bulk returns the pre-allocated valid JID")
    captured.each(&:call)
    check(store == [["first"]], "probe double: the commit callback publishes the original segment once")

    {pre: [], post: store, returned: ids}
  end

  # The existing direct bulk entry stays the immediate high-throughput path
  # with its JID-array contract and slicing.
  def run_direct_bulk_regression
    puts "\n[7] direct bulk high-throughput path"
    client = Sidekiq::Client.new(pool: Object.new)
    written = []
    client.define_singleton_method(:raw_push) do |payloads|
      written.concat(payloads)
    end
    jids = client.push_bulk(
      {"class" => ScenarioJob, "args" => [[1], [2], [3]], "batch_size" => 1}
    )
    check(jids.size == 3 && jids.all? { |jid| jid.is_a?(String) && jid.match?(/\A[0-9a-f]{24}\z/) },
          "direct Client#push_bulk still returns three JIDs")
    check(written.size == 3, "direct bulk keeps slicing and sending immediately")
    check(written.map { |payload| payload["args"].first } == [1, 2, 3],
          "direct bulk preserves input order")

    {returned_jids: jids.size, written: written.size}
  end

  # Client#push_prepared publishes an already-prepared segment verbatim.
  def run_push_prepared
    puts "\n[8] Client#push_prepared verbatim segment publish"
    client = Sidekiq::Client.new(pool: Object.new)
    written = []
    client.define_singleton_method(:raw_push) do |payloads|
      written.concat(payloads)
      true
    end
    payloads = [
      {"class" => "ScenarioJob", "args" => ["a"], "jid" => "a" * 24, "queue" => "default"},
      {"class" => "ScenarioJob", "args" => ["b"], "jid" => "b" * 24, "queue" => "default"}
    ]
    returned = client.push_prepared(payloads)
    check(returned == ["a" * 24, "b" * 24], "push_prepared returns the stable payload JIDs")
    check(written == payloads, "push_prepared sends the exact prepared payloads without re-allocation")
    check(client.push_prepared([]) == [], "push_prepared handles an empty segment")

    {published: written.size}
  end
end

if __FILE__ == $PROGRAM_NAME
  begin
    exit ScenarioRunner.new.run
  rescue StandardError => error
    puts "GSB_SCENARIO_RESULT=error: #{error.class}: #{error.message}"
    puts error.backtrace.first(12).join("\n")
    exit 1
  end
end
