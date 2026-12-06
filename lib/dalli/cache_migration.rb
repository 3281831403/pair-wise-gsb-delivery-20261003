# frozen_string_literal: true

# This public migration namespace intentionally co-locates its small value
# objects, decision plan, report, and orchestrator.
# rubocop:disable Style/OneClassPerFile

require_relative 'protocol/expiration'

module Dalli
  # Tools for replacing a cache node while carrying each entry's content and
  # expiration point to the replacement.
  #
  # The migration decision is immutable once the source reading is interpreted.
  # Retries always ask that decision for the remaining time at the current clock
  # value; they never restart from the source's original remaining TTL.
  module CacheMigration
    BaseError = defined?(::Dalli::DalliError) ? ::Dalli::DalliError : StandardError

    # Base class for cache-node migration failures.
    class Error < BaseError; end

    # Raised when the preserved expiration point has passed before a write.
    class ExpiredError < Error; end

    # Raised when the source node cannot provide an entry and expiration state.
    class SourceError < Error; end

    # Raised when the target node cannot accept the copied entry.
    class TargetError < Error; end

    # Minimal injectable clock. Tests may pass their own object implementing
    # +#now+, a callable, or a numeric fixed time.
    class Clock
      attr_accessor :now

      def initialize(now = Time.now.to_i)
        @now = now
      end

      def advance(seconds = 1)
        @now += seconds
        self
      end

      def call
        @now
      end

      def to_i
        @now.to_i
      end

      def self.coerce(clock)
        return clock if clock.is_a?(Clock)
        return new(clock) if clock.is_a?(Numeric)
        return clock if clock.respond_to?(:now) || clock.respond_to?(:call)
        return new(clock.to_i) if clock.respond_to?(:to_i)

        raise ArgumentError, "clock must be numeric or respond to #now or #call, got #{clock.class}"
      end

      def self.now(clock = nil)
        return Time.now.to_i if clock.nil?
        return clock.now if clock.respond_to?(:now)
        return clock.call if clock.respond_to?(:call)
        clock.to_i
      end
    end

    FixedClock = Clock

    # One copied cache entry plus its normalized expiration state.
    class Entry
      attr_reader :key, :value, :expiration, :cas, :flags, :raw

      def initialize(key:, value:, expiration:, cas: nil, flags: nil, raw: nil)
        unless expiration.is_a?(Protocol::Expiration)
          raise ArgumentError, 'expiration must be a Dalli::Protocol::Expiration'
        end

        @key = key.to_s
        @value = value
        @expiration = expiration
        @cas = cas
        @flags = flags
        @raw = raw
        freeze
      end

      def self.coerce(key, entry, clock: nil, now: nil)
        return entry if entry.is_a?(Entry)

        from_reading(key, entry, clock: clock, now: now)
      end

      def self.from_reading(key, reading, clock: nil, now: nil)
        expiration = Protocol::Expiration.from_reading(reading, clock: clock, now: now)
        value = read_attribute(reading, :value, :content, :data, :entry_value)
        cas_value = read_attribute(reading, :cas, :cas_id)
        flags = read_attribute(reading, :bitflags, :flags)

        new(key: key, value: value, expiration: expiration, cas: cas_value,
            flags: flags, raw: reading)
      end

      def self.read_attribute(object, *names)
        names.each do |name|
          if object.is_a?(Hash)
            return object[name] if object.key?(name)
            return object[name.to_s] if object.key?(name.to_s)
          elsif object.respond_to?(name)
            return object.public_send(name)
          elsif object.respond_to?(:[])
            return object[name]
          end
        end
        nil
      end
    end

    Attempt = Struct.new(:sequence, :at, :ttl, :encoding, :deadline, :remaining, :status,
                         :response, :error, :request_sent, keyword_init: true) do
      def success?
        status == :success
      end

      def failed?
        status == :failed
      end

      def expired?
        status == :expired
      end
    end

    # Result of one write attempt or a terminal expired decision.
    class Report
      attr_reader :key, :status, :attempts, :entry, :response, :error

      def initialize(key:, status:, attempts: [], entry: nil, response: nil, error: nil)
        @key = key
        @status = status
        @attempts = attempts
        @entry = entry
        @response = response
        @error = error
      end

      def success?
        status == :success
      end

      def expired?
        status == :expired
      end

      def failed?
        status == :failed
      end

      def writes
        attempts.map(&:ttl).compact
      end

      def wire_values
        attempts.map { |attempt| [attempt.encoding, attempt.ttl] }
      end

      def last_attempt
        attempts.last
      end

      alias requests attempts
      alias wire_attempts attempts

      def source_entry
        entry
      end
    end

    # Immutable expiration decision for one key. The deadline and its original
    # time basis are captured here; later clock movement only changes the
    # remaining value calculated against that deadline.
    class Plan
      attr_reader :key, :entry, :expiration, :clock, :created_at, :attempts

      def initialize(entry, clock: nil, now: nil)
        raise ArgumentError, 'entry must be a Dalli::CacheMigration::Entry' unless entry.is_a?(Entry)

        @entry = entry
        @key = entry.key
        @expiration = entry.expiration
        @clock = Clock.coerce(clock)
        @created_at = now ? Protocol::Expiration.numeric(now, name: :now) : Clock.now(@clock)
        @attempts = []
      end

      def self.from_remaining(key:, value:, remaining:, observed_at:, clock: nil, **entry_options)
        expiration = Protocol::Expiration.relative(remaining, observed_at)
        entry = Entry.new(key: key, value: value, expiration: expiration, **entry_options)
        new(entry, clock: clock || Clock.new(observed_at))
      end

      def deadline
        expiration.deadline
      end

      def time_at(at = nil)
        return Protocol::Expiration.numeric(at, name: :at) if at

        Clock.now(@clock)
      end

      def remaining_at(at = nil)
        expiration.remaining_at(time_at(at))
      end

      alias remaining_ttl_at remaining_at

      def expired?(at = nil)
        expiration.expired?(time_at(at))
      end

      def wire_encoding(at = nil, strategy: Protocol::Expiration::PRESERVE_STRATEGY)
        expiration.wire_encoding_at(time_at(at), strategy: strategy)
      end

      def ttl_at(at = nil, strategy: Protocol::Expiration::PRESERVE_STRATEGY)
        wire_encoding(at, strategy).value
      end

      def add_attempt(**attributes)
        attempt = Attempt.new(sequence: @attempts.size + 1, **attributes)
        @attempts << attempt
        attempt
      end
    end

    # Reads an entry from a source node and writes it to a target node using
    # the preserved deadline. The source and target may be Dalli clients or
    # small test doubles implementing the conventional read/set methods.
    class Copier
      attr_reader :clock, :source, :target, :strategy, :plans

      def initialize(source: nil, target: nil, clock: nil, strategy: Protocol::Expiration::PRESERVE_STRATEGY,
                     encoding: nil)
        @source = source
        @target = target
        @clock = Clock.coerce(clock)
        @strategy = encoding || strategy
        @plans = {}
      end

      def self.migrate(key, source, target, **options)
        new(source: source, target: target, **options).copy(key)
      end

      def observe(key, source: nil, at: nil)
        source ||= @source
        raise SourceError, 'a source node is required' unless source

        now = time_at(at)
        reading = read_source(source, key)
        entry = Entry.from_reading(key, reading, now: now)
        plan = Plan.new(entry, clock: @clock, now: now)
        @plans[key.to_s] = plan
        plan
      end

      def copy(key, source: nil, target: nil, at: nil)
        plan = @plans[key.to_s] || observe(key, source: source, at: at)
        write(plan, target: target || @target, at: at)
      end

      def copy!(key, source: nil, target: nil, at: nil)
        report = copy(key, source: source, target: target, at: at)
        raise_expired!(report) if report.expired?
        report
      end

      def retry(key, target: nil, at: nil)
        plan = @plans.fetch(key.to_s) do
          raise Error, "no observed migration decision for key #{key.inspect}"
        end
        write(plan, target: target || @target, at: at)
      end

      def retry!(key, target: nil, at: nil)
        report = self.retry(key, target: target, at: at)
        raise_expired!(report) if report.expired?
        report
      end

      def write(key_or_plan, target: nil, at: nil)
        plan = resolve_plan(key_or_plan)
        target ||= @target
        raise TargetError, 'a target node is required' unless target

        now = time_at(at)
        if plan.expired?(now)
          remaining = plan.remaining_at(now)
          plan.add_attempt(at: now, ttl: nil, encoding: nil, deadline: plan.deadline,
                           remaining: remaining, status: :expired)
          return Report.new(key: plan.key, status: :expired, attempts: plan.attempts, entry: plan.entry)
        end

        wire = plan.wire_encoding(now, strategy: @strategy)
        attempt = plan.add_attempt(at: now, ttl: wire.value, encoding: wire.kind,
                                   deadline: plan.deadline, remaining: wire.remaining, status: :pending)

        begin
          response = write_to_target(target, plan.entry, wire.value)
        rescue StandardError => error
          attempt.status = :failed
          attempt.error = error
          attempt.request_sent = request_sent?(error)
          raise
        else
          attempt.status = :success
          attempt.response = response
          Report.new(key: plan.key, status: :success, attempts: plan.attempts,
                     entry: plan.entry, response: response)
        end
      end

      def plan_for(key)
        @plans[key.to_s]
      end

      alias migrate copy
      alias run copy

      private

      def time_at(at)
        return Protocol::Expiration.numeric(at, name: :at) if at

        Clock.now(@clock)
      end

      def resolve_plan(key_or_plan)
        case key_or_plan
        when Plan
          key_or_plan
        when String, Symbol
          @plans[key_or_plan.to_s] || raise(Error, "no observed migration decision for key #{key_or_plan.inspect}")
        else
          raise ArgumentError, 'expected a key or CacheMigration::Plan'
        end
      end

      def read_source(source, key)
        if source.is_a?(Hash)
          return source[key] if source.key?(key)
          return source[key.to_s] if source.key?(key.to_s)
        end

        if source.respond_to?(:read_entry)
          source.read_entry(key)
        elsif source.respond_to?(:get_with_metadata)
          source.get_with_metadata(key, return_ttl_remaining: true)
        elsif source.respond_to?(:fetch_entry)
          source.fetch_entry(key)
        elsif source.respond_to?(:get_entry)
          source.get_entry(key)
        elsif source.respond_to?(:get)
          source.get(key)
        else
          raise SourceError, "source #{source.class} does not provide a readable cache entry"
        end
      end

      def write_to_target(target, entry, ttl)
        if target.respond_to?(:set)
          target.set(entry.key, entry.value, ttl)
        elsif target.respond_to?(:write_entry)
          target.write_entry(entry.key, entry.value, ttl)
        elsif target.respond_to?(:write)
          target.write(entry.key, entry.value, ttl)
        elsif target.respond_to?(:store)
          target.store(entry.key, entry.value, ttl)
        else
          raise TargetError, "target #{target.class} does not provide a set/write operation"
        end
      end

      def request_sent?(error)
        error.respond_to?(:request_sent?) && error.request_sent?
      end

      def raise_expired!(report)
        attempt = report.last_attempt
        raise ExpiredError,
              "key #{report.key.inspect} expired at time #{attempt&.at}; deadline was #{attempt&.deadline}"
      end
    end

    Planner = Plan
    ExpirationPlan = Plan
    MigrationPlan = Plan
    Decision = Plan
    TtlKeeper = Plan
    TtlTracker = Plan
    ExpiryTracker = Plan
    CopyResult = Report
    MigrationReport = Report
    Migrator = Copier
    Replicator = Copier
    CacheCopier = Copier
    EntryCopier = Copier
    NodeMigrator = Copier
    NodeReplacement = Copier
    CacheNodeMigrator = Copier
    CacheNodeReplacement = Copier
    Migration = Copier
    Expiration = Protocol::Expiration
    Deadline = Protocol::Expiration
    TtlValue = Protocol::Expiration
    Expiry = Protocol::Expiration
  end

  CacheNodeMigration = CacheMigration
  CacheReplication = CacheMigration
  NodeReplication = CacheMigration
  NodeMigration = CacheMigration::Copier
  CacheMigrator = CacheMigration::Copier
  NodeMigrator = CacheMigration::Copier
  CacheNodeMigrator = CacheMigration::Copier
  CacheNodeReplacement = CacheMigration::Copier
  TtlPreserver = CacheMigration::Plan
  ExpirationPreserver = CacheMigration::Plan
  Expiration = Protocol::Expiration
  Ttl = Protocol::Expiration
end

# rubocop:enable Style/OneClassPerFile
