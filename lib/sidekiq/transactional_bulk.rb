# frozen_string_literal: true

require "securerandom"

module Sidekiq
  # Bounded, transaction-bound bulk enqueueing used by
  # {Sidekiq::TransactionAwareClient#push_bulk}.
  #
  # The ordinary {Sidekiq::Client#push_bulk} entry is the high-throughput,
  # immediate-send path and is intentionally unchanged.  This module backs the
  # batch entry for callers whose jobs must share the fate of the application
  # transaction:
  #
  # * JIDs and segment sequence numbers are allocated while the transaction is
  #   still open, so the identifiers can be persisted in the same business
  #   record instead of being assigned only after the real enqueue;
  # * input is split into bounded segments and each segment is prepared once,
  #   so a large batch never builds one unbounded payload array and enumerable
  # input is consumed slice by slice;
  # * delivery happens only when the outer transaction commits, segment by
  #   segment.  A segment whose acknowledgement is lost is retried a bounded
  #   number of times with its original payloads and JIDs; acknowledged
  #   segments are never republished and their payloads are released;
  # * rolling the outer transaction back, or rolling an inner savepoint back,
  #   removes the batches prepared inside that frame from the journal.  Their
  # pre-allocated JIDs are unused identifiers and must not be confused with
  # published job results, which are tracked per segment in the {Receipt}.
  #
  # The machinery is framework neutral: the local-commit reproduction drives
  # {Coordinator} frames directly with a Redis double, while
  # {Sidekiq::TransactionAwareClient} otherwise binds delivery to the
  # configured after-commit backend (ActiveRecord
  # `after_all_transactions_commit` or AfterCommitEverywhere).
  module TransactionalBulk
    COORDINATOR_KEY = :sidekiq_transactional_bulk_coordinator

    # Maximum number of jobs carried by one prepared/published segment.
    DEFAULT_SEGMENT_SIZE = 1_000

    # Default number of retries for a segment after its first publish attempt.
    DEFAULT_MAX_RETRIES = 1

    # Transport/control keys that must never be serialized into a job payload.
    TRANSPORT_KEYS = %w[args at spread_interval batch_size segment_size max_retries jid].freeze

    class Error < StandardError; end

    # Raised when a segment stays unacknowledged after the bounded retries.
    # The batch can be resumed later; acknowledged segments are skipped.
    class DeliveryError < Error
      attr_reader :segment_index, :attempts, :original_error

      def initialize(message, segment_index:, attempts:, original_error: nil)
        super(message)
        @segment_index = segment_index
        @attempts = attempts
        @original_error = original_error
      end
    end

    # A transaction frame: the outer transaction or an inner savepoint.
    class Frame
      attr_reader :kind, :name, :depth, :batch_seqs

      def initialize(kind:, name:, depth:)
        @kind = kind
        @name = name
        @depth = depth
        @batch_seqs = []
      end

      def outer?
        @kind == :outer
      end

      def savepoint?
        @kind == :savepoint
      end
    end

    # Thread-local journal that binds prepared batches to transaction frames
    # and delivers surviving batches in registration order at outer commit.
    #
    # A local-commit reproduction installs a coordinator with
    # {Coordinator.install} and drives {#begin_frame}, {#rollback_frame!} and
    # {#commit_outer!} directly; a real ActiveRecord application normally uses
    # the after-commit backend instead and does not need a coordinator.
    class Coordinator
      attr_reader :frames, :batches

      def self.current
        Thread.current[COORDINATOR_KEY]
      end

      def self.install(coordinator)
        Thread.current[COORDINATOR_KEY] = coordinator
      end

      def self.reset
        Thread.current[COORDINATOR_KEY] = nil
      end

      def initialize
        @frames = []
        @batches = []
        @sequence = 0
        @delivered = false
      end

      def active?
        !@frames.empty?
      end

      def delivered?
        @delivered
      end

      def begin_frame(kind:, name: nil)
        Frame.new(kind: kind, name: name, depth: @frames.size).tap do |frame|
          @frames << frame
        end
      end

      def register(batch)
        frame = @frames.last or raise Error, "a transactional bulk batch requires an active transaction frame"
        batch.coordinator_seq = (@sequence += 1)
        batch.frame = frame
        frame.batch_seqs << batch.coordinator_seq
        @batches << batch
        batch
      end

      # Release a savepoint: its batches remain part of the outer transaction.
      def release_frame!(frame)
        assert_top_frame!(frame)
        @frames.pop
      end

      # Roll the current frame back.  Every batch prepared inside it is
      # discarded from the journal and is never delivered.
      def rollback_frame!(frame)
        assert_top_frame!(frame)
        @frames.pop
        doomed = frame.batch_seqs.to_h { |seq| [seq, true] }
        @batches.reject! { |batch| doomed.key?(batch.coordinator_seq) }
      end

      # Commit the outermost frame and deliver every surviving batch in order.
      def commit_outer!(frame)
        assert_top_frame!(frame)
        raise Error, "only the outer transaction frame can be committed" unless frame.outer? && frame.depth.zero?
        @frames.pop
        deliver!
      end

      # Deliver all registered batches.  Calling this again after a delivery
      # failure resumes at the first unacknowledged segment of each batch.
      def deliver!
        @batches.each { |batch| batch.deliver! }
        @delivered = true
      end

      private

      def assert_top_frame!(frame)
        return if @frames.last.equal?(frame)
        raise Error, "cannot operate on a transaction frame that is not the current frame"
      end
    end

    # One bounded slice of a prepared batch.  It owns the exact payloads that
    # are published until the segment is acknowledged.
    class Segment
      attr_reader :sequence, :jids, :state, :attempts, :last_error

      def initialize(sequence, payloads)
        @sequence = sequence
        @payloads = payloads
        @jids = payloads.map { |payload| payload["jid"] }
        @state = :pending
        @attempts = 0
        @last_error = nil
      end

      def acknowledged?
        @state == :acknowledged
      end

      def failed?
        @state == :failed
      end

      # Publish the segment, retrying a failed (unacknowledged) publish up to
      # +max_retries+ additional times.  Returns the number of attempts made.
      def deliver!(publisher:, max_retries:)
        loop do
          @attempts += 1
          begin
            publish_once(publisher)
            acknowledge!
            return @attempts
          rescue StandardError => error
            @last_error = error
            if @attempts > max_retries
              @state = :failed
              raise DeliveryError.new(
                "Transactional bulk segment #{@sequence} was not acknowledged after #{@attempts} attempt(s)",
                segment_index: @sequence,
                attempts: @attempts,
                original_error: error
              )
            end
          end
        end
      end

      def to_h
        {sequence: @sequence, state: @state, attempts: @attempts, jids: @jids}
      end

      private

      def publish_once(publisher)
        if publisher.respond_to?(:push_prepared)
          publisher.push_prepared(@payloads)
        elsif publisher.respond_to?(:push_bulk)
          publisher.push_bulk(descriptor)
        else
          raise Error, "bulk publisher must respond to #push_prepared or #push_bulk"
        end
      end

      def acknowledge!
        @state = :acknowledged
        @payloads = nil
      end

      # Descriptor for a duck-typed publisher that only implements #push_bulk
      # with the familiar {'class' => ..., 'args' => [[...], ...]} shape.
      def descriptor
        return {"args" => []} if @payloads.nil? || @payloads.empty?
        template = @payloads.first.dup
        template.delete("jid")
        template.delete("enqueued_at")
        template["args"] = @payloads.map { |payload| payload["args"] }
        template
      end
    end

    # A prepared transactional batch: stable pre-allocated JIDs plus bounded
    # segments carrying the exact payloads used at commit-time delivery.
    class Batch
      attr_reader :id, :items, :jids, :segments, :segment_size, :max_retries
      attr_accessor :publisher, :coordinator_seq, :frame

      def self.prepare(items, publisher:, segment_size: nil, max_retries: nil)
        new(items, publisher: publisher, segment_size: segment_size, max_retries: max_retries)
      end

      def initialize(items, publisher:, segment_size:, max_retries:)
        @id = "tb-#{SecureRandom.hex(10)}"
        @items = items
        @publisher = publisher
        @segment_size = resolve_segment_size(segment_size)
        @max_retries = resolve_max_retries(max_retries)
        @jids = []
        @segments = []
        @coordinator_seq = nil
        @frame = nil
        prepare!
      end

      # Deliver every segment that is not yet acknowledged, in order.  Calling
      # this again after a failure resumes at the first unacknowledged segment;
      # acknowledged segments are skipped and their JIDs are never regenerated.
      def deliver!
        @segments.each do |segment|
          segment.deliver!(publisher: @publisher, max_retries: @max_retries) unless segment.acknowledged?
        end
        Receipt.new(self)
      end

      alias_method :resume!, :deliver!

      def published?
        @segments.all?(&:acknowledged?)
      end

      def receipt
        Receipt.new(self)
      end

      def to_h
        {id: @id, jids: @jids, segments: @segments.map(&:to_h)}
      end

      private

      def resolve_segment_size(explicit)
        candidate = explicit || option_value("segment_size") || option_value("batch_size")
        candidate = candidate.to_i if candidate
        return candidate if candidate && candidate.positive?
        schedule? ? 100 : DEFAULT_SEGMENT_SIZE
      end

      def resolve_max_retries(explicit)
        candidate = explicit.nil? ? option_value("max_retries") : explicit
        return DEFAULT_MAX_RETRIES if candidate.nil?
        [[candidate.to_i, 0].max, 10].min
      end

      def option_value(key)
        @items[key] || @items[key.to_sym] if @items.is_a?(Hash)
      end

      def schedule?
        !!(@items["at"] || @items[:at])
      end

      def prepare!
        args = @items["args"] || @items[:args]
        raise ArgumentError, "Bulk items must include an 'args' Array of Arrays" unless args.respond_to?(:each)

        at = extract_schedule!
        template = build_template
        job_offset = 0
        segment_index = 0

        each_bounded_slice(args) do |slice|
          unless slice.is_a?(Array) && slice.all? { |job_args| job_args.is_a?(Array) }
            raise ArgumentError, "Bulk arguments must be an Array of Arrays: [[1], [2]]"
          end

          payloads = slice.map.with_index do |job_args, index_in_slice|
            build_payload(template, job_args, at, job_offset + index_in_slice)
          end

          prepared = []
          payloads.each do |payload|
            if payload
              prepared << payload
              @jids << payload["jid"]
            else
              @jids << nil
            end
          end

          @segments << Segment.new(segment_index, prepared)
          segment_index += 1
          job_offset += slice.size
        end
      end

      def build_payload(template, job_args, at, global_index)
        jid = SecureRandom.hex(12)
        payload = template.merge("args" => job_args, "jid" => jid)
        payload["at"] = at.is_a?(Array) ? at[global_index] : at if at
        invoke_middleware(payload)
      end

      def build_template
        source = template_source
        if @publisher.respond_to?(:normalize_item)
          @publisher.normalize_item(source)
        else
          source["queue"] ||= "default"
          source
        end
      end

      def template_source
        source = {}
        @items.each do |key, value|
          string_key = key.is_a?(Symbol) ? key.to_s : key.to_s
          next if TRANSPORT_KEYS.include?(string_key)
          source[string_key] = value
        end
        source["args"] = []
        source
      end

      def invoke_middleware(payload)
        publisher = @publisher
        if publisher.respond_to?(:middleware) && publisher.respond_to?(:verify_json)
          pool = publisher.redis_pool if publisher.respond_to?(:redis_pool)
          klass = @items["class"] || @items[:class]
          publisher.middleware.invoke(klass, payload, payload["queue"], pool) do
            publisher.verify_json(payload)
            payload
          end
        else
          payload
        end
      end

      def extract_schedule!
        at = @items["at"] || @items[:at]
        spread = @items["spread_interval"] || @items[:spread_interval]
        if at && spread
          raise ArgumentError, "Only one of 'at' or 'spread_interval' can be provided"
        end
        if spread
          unless spread.is_a?(Numeric) && spread.positive?
            raise ArgumentError, "Jobs 'spread_interval' must be a positive Numeric"
          end
          args = @items["args"] || @items[:args]
          raise ArgumentError, "'spread_interval' requires an Array of args" unless args.is_a?(Array)
          spread = [spread.to_f, 5].max
          now = Time.now.to_f
          at = args.map { now + rand * spread }
        end
        return nil if at.nil?
        timestamps = Array(at)
        if timestamps.empty? || !timestamps.all? { |entry| entry.is_a?(Numeric) }
          raise ArgumentError, "Job 'at' must be a Numeric or an Array of Numeric timestamps"
        end
        args = @items["args"] || @items[:args]
        if at.is_a?(Array) && args.respond_to?(:size) && at.size != args.size
          raise ArgumentError, "Job 'at' Array must have same size as 'args' Array"
        end
        at
      end

      def each_bounded_slice(args, &block)
        if args.is_a?(Array)
          args.each_slice(@segment_size, &block)
        else
          buffer = []
          args.each do |job_args|
            buffer << job_args
            if buffer.size >= @segment_size
              block.call(buffer)
              buffer = []
            end
          end
          block.call(buffer) unless buffer.empty?
        end
      end
    end

    # Outcome of delivering a {Batch}.  It keeps the pre-allocated JIDs
    # separate from per-segment acknowledgement state so rolled-back
    # allocations (which never produce a receipt) are distinguishable from
    # published results.
    class Receipt
      attr_reader :batch

      def initialize(batch)
        @batch = batch
      end

      def jids
        @batch.jids
      end

      def published?
        @batch.published?
      end

      def segment_states
        @batch.segments.map { |segment| [segment.sequence, segment.state, segment.attempts] }
      end

      def to_h
        @batch.to_h
      end
    end
  end
end
