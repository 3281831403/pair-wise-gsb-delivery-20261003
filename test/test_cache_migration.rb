# frozen_string_literal: true

require 'minitest/autorun'
require_relative '../lib/dalli'

class CacheMigrationTest < Minitest::Test
  ThirtyDays = 30 * 24 * 60 * 60

  class FixedClock
    attr_accessor :now

    def initialize(now)
      @now = now
    end

    def advance(seconds)
      @now += seconds
      self
    end
  end

  class ScriptedSource
    attr_reader :reads

    def initialize(entries)
      @entries = entries
      @reads = []
    end

    def get_with_metadata(key, **options)
      @reads << [key, options]
      @entries.fetch(key)
    end
  end

  class RecordingTarget
    attr_reader :writes

    def initialize(fail_first_write: false)
      @writes = []
      @fail_first_write = fail_first_write
      @first_write = true
    end

    def set(key, value, ttl)
      @writes << { key: key, value: value, ttl: ttl }
      if @fail_first_write && @first_write
        @first_write = false
        raise Dalli::RetryableNetworkError.new('connection closed after write', request_sent: true)
      end
      true
    end
  end

  def test_relative_deadline_is_anchored_once_and_reused_by_retries
    expiration = Dalli::Protocol::Expiration.relative(8, 1000)

    assert_equal 1008, expiration.deadline
    assert_equal 6, expiration.wire_ttl_at(1002)
    assert_equal 2, expiration.wire_ttl_at(1006)
    assert_equal 1008, expiration.wire_encoding_at(1006).deadline

    error = assert_raises(Dalli::Protocol::Expiration::ExpiredError) do
      expiration.wire_ttl_at(1009)
    end
    assert_equal 1009, error.at
    assert_equal 1008, error.deadline
  end

  def test_copier_preserves_deadline_across_failed_write_and_later_retry
    clock = FixedClock.new(1000)
    source = ScriptedSource.new('item' => { value: 'payload', ttl_remaining: 8 })
    target = RecordingTarget.new(fail_first_write: true)
    copier = Dalli::CacheMigration::Copier.new(source: source, target: target, clock: clock)

    plan = copier.observe('item')
    assert_equal 1008, plan.deadline
    assert_equal 1, source.reads.size
    assert_equal({ return_ttl_remaining: true }, source.reads.first.last)

    clock.advance(2)
    assert_raises(Dalli::RetryableNetworkError) { copier.copy('item') }
    assert_equal [{ key: 'item', value: 'payload', ttl: 6 }], target.writes
    assert_equal :failed, plan.attempts.last.status
    assert_predicate plan.attempts.last.error, :request_sent?

    clock.advance(4)
    retry_report = copier.retry('item')
    assert retry_report.success?
    assert_equal [6, 2], target.writes.map { |write| write[:ttl] }
    assert_equal [1008, 1008], plan.attempts.map(&:deadline)
    assert_equal 1, source.reads.size, 'retries must reuse the source decision'

    clock.advance(3)
    expired_report = copier.retry('item')
    assert expired_report.expired?
    assert_equal 2, target.writes.size, 'an expired decision must not issue another write'
    assert_equal :expired, plan.attempts.last.status
    assert_nil plan.attempts.last.ttl
    assert_equal [6, 2], target.writes.map { |write| write[:ttl] }

    assert_raises(Dalli::CacheMigration::ExpiredError) { copier.retry!('item') }
    assert_equal 2, target.writes.size
  end

  def test_permanent_entry_remains_permanent_at_every_attempt
    clock = FixedClock.new(1000)
    source = ScriptedSource.new('forever' => { value: 'stable', ttl_remaining: -1 })
    target = RecordingTarget.new
    copier = Dalli::CacheMigration::Copier.new(source: source, target: target, clock: clock)

    plan = copier.observe('forever')
    assert plan.expiration.permanent?

    clock.advance(10_000)
    report = copier.copy('forever')
    assert report.success?
    assert_equal [{ key: 'forever', value: 'stable', ttl: 0 }], target.writes
    assert_equal :permanent, plan.attempts.last.encoding
  end

  def test_absolute_deadline_just_over_thirty_days_is_emitted_as_absolute_time
    base = 1_790_000_000
    deadline = base + ThirtyDays + 1
    expiration = Dalli::Protocol::Expiration.absolute(deadline)

    wire = expiration.wire_encoding_at(base + 120)
    assert_equal :absolute, wire.kind
    assert_equal deadline, wire.value
    expiration.verify_wire!(deadline, base + 120)

    source = ScriptedSource.new('long' => { value: 'long-value', expires_at: deadline })
    target = RecordingTarget.new
    copier = Dalli::CacheMigration::Copier.new(source: source, target: target,
                                                clock: FixedClock.new(base + 120))
    report = copier.copy('long')

    assert report.success?
    assert_equal deadline, target.writes.first[:ttl]
    assert_equal :absolute, report.last_attempt.encoding
  end

  def test_thirty_days_exact_stays_relative_and_one_second_over_uses_absolute
    base = 1_790_000_000
    boundary = Dalli::Protocol::Expiration.relative(ThirtyDays, base)
    boundary_wire = boundary.wire_encoding_at(base, strategy: :protocol)
    assert_equal :relative, boundary_wire.kind
    assert_equal ThirtyDays, boundary_wire.value

    over_boundary = Dalli::Protocol::Expiration.relative(ThirtyDays + 1, base)
    over_wire = over_boundary.wire_encoding_at(base, strategy: :protocol)
    assert_equal :absolute, over_wire.kind
    assert_equal base + ThirtyDays + 1, over_wire.value
  end

  def test_missing_clock_basis_or_ttl_signal_is_not_treated_as_permanent
    error = assert_raises(Dalli::Protocol::Expiration::MissingBasisError) do
      Dalli::Protocol::Expiration.from_reading({ value: 'unknown' }, now: 1000)
    end
    assert_match(/no TTL/, error.message)

    zero_remaining = Dalli::Protocol::Expiration.from_reading({ ttl_remaining: 0 }, now: 1000)
    assert_equal :relative, zero_remaining.kind
    assert_equal 1000, zero_remaining.deadline
    assert zero_remaining.expired?(1000)

    permanent = Dalli::Protocol::Expiration.from_reading({ ttl_remaining: -1 }, now: 1000)
    assert permanent.permanent?
  end

  def test_ordinary_set_continues_to_interpret_its_old_ttl_arguments
    assert_equal Dalli::Protocol::Expiration, Dalli::CacheMigration::Expiration
    assert_equal Dalli::Protocol::Expiration, Dalli::CacheMigration::Deadline
    assert_equal 'Dalli::Deadline', Dalli::Deadline.name
    assert_equal 8, Dalli::Protocol::TtlSanitizer.sanitize(8)
    assert_equal ThirtyDays, Dalli::Protocol::TtlSanitizer.sanitize(ThirtyDays)

    before_now = Time.now.to_i
    long_ttl = 365 * 24 * 60 * 60
    sanitized_long_ttl = Dalli::Protocol::TtlSanitizer.sanitize(long_ttl)
    assert_in_delta before_now + long_ttl, sanitized_long_ttl, 2

    command = Dalli::Protocol::Meta::RequestFormatter.meta_set(key: 'plain', value: 'v', ttl: 8)
    assert_equal "ms plain 1 c T8 MS\r\n", command
  end
end
