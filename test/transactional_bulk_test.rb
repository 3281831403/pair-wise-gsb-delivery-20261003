# frozen_string_literal: true

# Dependency-free tests for transactional bulk pushing.  They use a local
# coordinator and publisher/Redis doubles instead of ActiveRecord or a live
# Redis, matching the task's "local commit + Redis stub" reproduction.
#
# Run:
#   F:/Tools/Ruby40-x64/bin/ruby.exe -Ilib test/transactional_bulk_test.rb

require "minitest/autorun"
require "set"

$LOAD_PATH.unshift(File.expand_path("../lib", __dir__)) unless $LOAD_PATH.include?(File.expand_path("../lib", __dir__))

require "sidekiq"
require "sidekiq/transaction_aware_client"

class TransactionalBulkTestJob
  include Sidekiq::Job

  def perform(*_args); end
end

# Publisher double that behaves like Sidekiq::Client#push_prepared and can
# script lost acknowledgements per segment key.
class RecordingPublisher
  attr_reader :segments, :attempts

  def initialize(fail_once: [], always_fail: [])
    @segments = []
    @attempts = Hash.new(0)
    @fail_once = fail_once.to_set
    @always_fail = always_fail.to_set
  end

  def recover!
    @always_fail.clear
  end

  def push_prepared(payloads)
    key = payloads.map { |payload| payload["args"].first }.join(",")
    @attempts[key] += 1
    if @always_fail.include?(key) || (@fail_once.include?(key) && @attempts[key] == 1)
      raise IOError, "simulated lost acknowledgement for #{key}"
    end
    @segments << payloads
    payloads.map { |payload| payload["jid"] }
  end
end

class TestTransactionalBulk < Minitest::Test
  def setup
    Sidekiq::TransactionalBulk::Coordinator.reset
  end

  def teardown
    Sidekiq::TransactionalBulk::Coordinator.reset
  end

  def build_client(publisher, backend: nil)
    client = Sidekiq::TransactionAwareClient.allocate
    client.instance_variable_set(:@redis_client, publisher)
    client.instance_variable_set(:@transaction_backend, backend || ->(&block) { block.call })
    client
  end

  def items(args, **extra)
    {"class" => TransactionalBulkTestJob, "args" => args}.merge(extra)
  end

  def test_preallocates_stable_jids_and_publishes_them_at_outer_commit
    publisher = RecordingPublisher.new
    coord = Sidekiq::TransactionalBulk::Coordinator.new
    Sidekiq::TransactionalBulk::Coordinator.install(coord)
    client = build_client(publisher)

    outer = coord.begin_frame(kind: :outer)
    jids = client.push_bulk(items([["a"], ["b"], ["c"]]), segment_size: 2)

    assert_equal 3, jids.size
    jids.each { |jid| assert_match(/\A[0-9a-f]{24}\z/, jid) }
    assert_empty publisher.segments

    coord.commit_outer!(outer)

    published_jids = publisher.segments.flatten.map { |payload| payload["jid"] }
    assert_equal jids, published_jids
    assert_equal [["a", "b"], ["c"]], publisher.segments.map { |segment| segment.map { |p| p["args"].first } }
    assert coord.delivered?
  end

  def test_rollback_discards_batches_and_publishes_nothing
    publisher = RecordingPublisher.new
    coord = Sidekiq::TransactionalBulk::Coordinator.new
    Sidekiq::TransactionalBulk::Coordinator.install(coord)
    client = build_client(publisher)

    outer = coord.begin_frame(kind: :outer)
    jids = client.push_bulk(items([["a"], ["b"]]), segment_size: 1)
    coord.rollback_frame!(outer)

    assert_empty publisher.segments
    assert_empty coord.batches
    assert_equal 2, jids.size
    refute coord.delivered?
  end

  def test_savepoint_rollback_excludes_inner_batch_from_outer_delivery
    publisher = RecordingPublisher.new
    coord = Sidekiq::TransactionalBulk::Coordinator.new
    Sidekiq::TransactionalBulk::Coordinator.install(coord)
    client = build_client(publisher)

    outer = coord.begin_frame(kind: :outer)
    savepoint = coord.begin_frame(kind: :savepoint, name: "inner")
    inner_jids = client.push_bulk(items([["inner"]]), segment_size: 1)
    coord.rollback_frame!(savepoint)

    outer_jids = client.push_bulk(items([["outer"]]), segment_size: 1)
    coord.commit_outer!(outer)

    markers = publisher.segments.flatten.map { |payload| payload["args"].first }
    assert_equal ["outer"], markers
    published = publisher.segments.flatten.map { |payload| payload["jid"] }
    assert_equal outer_jids, published
    refute_includes published, inner_jids.first
  end

  def test_retry_resumes_only_the_unacknowledged_segment
    publisher = RecordingPublisher.new(fail_once: ["c"])
    batch = Sidekiq::TransactionalBulk::Batch.prepare(
      items([["a"], ["b"], ["c"]]), publisher: publisher, segment_size: 2, max_retries: 1
    )

    receipt = batch.deliver!

    assert receipt.published?
    assert_equal({"a,b" => 1, "c" => 2}, publisher.attempts)
    assert_equal 2, publisher.segments.size
    assert_equal [:acknowledged, :acknowledged], batch.segments.map(&:state)
    assert_equal [[0, :acknowledged, 1], [1, :acknowledged, 2]], receipt.segment_states
  end

  def test_exhausted_segment_can_resume_from_first_unacknowledged
    publisher = RecordingPublisher.new(always_fail: ["c"])
    batch = Sidekiq::TransactionalBulk::Batch.prepare(
      items([["a"], ["b"], ["c"]]), publisher: publisher, segment_size: 2, max_retries: 0
    )

    error = assert_raises(Sidekiq::TransactionalBulk::DeliveryError) { batch.deliver! }
    assert_equal 1, error.segment_index
    assert_equal 1, error.attempts
    assert_equal 1, publisher.attempts["a,b"]
    assert_equal 1, publisher.attempts["c"]
    assert_equal :failed, batch.segments.last.state

    publisher.recover!
    receipt = batch.resume!
    assert receipt.published?
    assert_equal 1, publisher.attempts["a,b"], "acknowledged segment is not republished"
    assert_equal 2, publisher.attempts["c"], "resume retries only the unacknowledged segment"
    assert_equal 2, publisher.segments.size
  end

  def test_default_retry_budget_allows_one_retry
    publisher = RecordingPublisher.new(fail_once: ["c"])
    batch = Sidekiq::TransactionalBulk::Batch.prepare(
      items([["c"]]), publisher: publisher, segment_size: 1
    )

    assert batch.deliver!.published?
    assert_equal 2, publisher.attempts["c"]
  end

  def test_probe_style_double_defers_push_bulk_until_backend_callback
    store = []
    captured = []
    core = Object.new
    core.define_singleton_method(:push_bulk) { |payload| store.concat(payload["args"]); ["jid"] }
    client = build_client(core, backend: ->(&block) { captured << block })

    ids = client.push_bulk({"args" => [["first"]]})

    assert_equal [], store
    assert_equal 1, captured.size
    assert_kind_of Array, ids
    assert_match(/\A[0-9a-f]{24}\z/, ids.first)
    captured.each(&:call)
    assert_equal [["first"]], store
  end

  def test_backend_path_rollback_discards_callbacks
    store = []
    callbacks = []
    core = Object.new
    core.define_singleton_method(:push_prepared) { |payloads| store.concat(payloads) }
    client = build_client(core, backend: ->(&block) { callbacks << block })

    ids = client.push_bulk(items([["a"], ["b"]]), segment_size: 1)
    assert_equal 2, ids.size
    callbacks.clear
    assert_empty store
  end

  def test_segment_cap_and_batch_size_option
    client = Sidekiq::Client.new(pool: Object.new)
    batch = Sidekiq::TransactionalBulk::Batch.prepare(
      items((1..5).map { |index| [index] }, "batch_size" => 2),
      publisher: client
    )
    assert_equal [2, 2, 1], batch.segments.map { |segment| segment.jids.size }

    prepared = Sidekiq::TransactionalBulk::Batch.prepare(
      items([["a"], ["b"], ["c"]]), publisher: client, segment_size: 2
    )
    assert_equal [2, 1], prepared.segments.map { |segment| segment.jids.size }
  end

  def test_direct_client_push_bulk_remains_immediate_high_throughput_path
    client = Sidekiq::Client.new(pool: Object.new)
    written = []
    client.define_singleton_method(:raw_push) do |payloads|
      written.concat(payloads)
    end

    jids = client.push_bulk(
      {"class" => TransactionalBulkTestJob, "args" => [[1], [2], [3]], "batch_size" => 1}
    )

    assert_equal 3, jids.size
    assert_equal [1, 2, 3], written.map { |payload| payload["args"].first }
  end

  def test_push_prepared_publishes_exact_payloads_without_new_jids
    client = Sidekiq::Client.new(pool: Object.new)
    written = []
    client.define_singleton_method(:raw_push) do |payloads|
      written.concat(payloads)
    end

    payloads = [{"class" => "Job", "args" => ["x"], "jid" => "a" * 24, "queue" => "default"}]
    assert_equal ["a" * 24], client.push_prepared(payloads)
    assert_same payloads.first, written.first
    assert_equal [], client.push_prepared([])
  end
end
