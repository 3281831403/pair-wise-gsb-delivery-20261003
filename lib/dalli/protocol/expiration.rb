# frozen_string_literal: true

require_relative 'ttl_sanitizer'

module Dalli
  module Protocol
    # Normalizes the expiration encodings used by cache entries and preserves
    # one absolute deadline when an entry is copied to a replacement node.
    #
    # The supported source encodings are:
    # * +:relative+ - a remaining number of seconds anchored to a read time.
    # * +:absolute+ - a Unix-time expiration point.
    # * +:permanent+ - no expiration (+t-1+ metadata or wire TTL +0+).
    class Expiration
      RELATIVE = :relative
      ABSOLUTE = :absolute
      PERMANENT = :permanent
      KINDS = [RELATIVE, ABSOLUTE, PERMANENT].freeze
      PROTOCOL_STRATEGY = :protocol
      PRESERVE_STRATEGY = :preserve
      STRATEGIES = [RELATIVE, ABSOLUTE, PERMANENT, PROTOCOL_STRATEGY, PRESERVE_STRATEGY].freeze

      BaseError = defined?(::Dalli::DalliError) ? ::Dalli::DalliError : StandardError

      # Raised when a preserved deadline has already passed at an attempt time.
      class ExpiredError < BaseError
        attr_reader :deadline, :at, :remaining

        def initialize(deadline:, at:, remaining:)
          @deadline = deadline
          @at = at
          @remaining = remaining
          super("cache entry expired at time #{at}; preserved deadline was #{deadline}")
        end
      end

      # Raised when an expiration encoding or value is not supported.
      class InvalidEncodingError < ArgumentError; end

      # Raised when a read value lacks enough time basis to derive a deadline.
      class MissingBasisError < BaseError; end

      # The integer value and explicit protocol kind that should reach the wire.
      WireEncoding = Struct.new(:kind, :value, :deadline, :remaining, keyword_init: true)

      attr_reader :kind, :value, :observed_at, :deadline

      def initialize(kind:, value:, observed_at: nil, deadline: nil)
        @kind = self.class.normalize_kind(kind)
        unless KINDS.include?(@kind)
          raise InvalidEncodingError, "unknown expiration encoding #{kind.inspect}"
        end

        @value = self.class.numeric(value, name: 'value')
        @observed_at = observed_at.nil? ? nil : self.class.numeric(observed_at, name: 'observed_at')
        @deadline = deadline.nil? ? nil : self.class.numeric(deadline, name: 'deadline')
        validate!
        freeze
      end

      def self.permanent
        new(kind: PERMANENT, value: 0)
      end

      def self.relative(remaining, observed_at)
        remaining_value = numeric(remaining, name: 'remaining')
        observed_at_value = numeric(observed_at, name: 'observed_at')
        raise InvalidEncodingError, 'remaining TTL cannot be negative' if remaining_value.negative?

        new(kind: RELATIVE, value: remaining_value, observed_at: observed_at_value,
            deadline: observed_at_value + remaining_value)
      end

      def self.absolute(timestamp)
        timestamp_value = numeric(timestamp, name: 'timestamp')
        new(kind: ABSOLUTE, value: timestamp_value, observed_at: timestamp_value, deadline: timestamp_value)
      end

      # Builds an expiration from a metadata hash, CacheResult-like object, or
      # a bare numeric remaining TTL. A missing expiration signal is an error:
      # it must not be silently interpreted as a permanent entry.
      def self.from_reading(reading, clock: nil, now: nil)
        return relative(reading, clock_now(clock)) if reading.is_a?(Numeric)

        current_time = numeric(now || clock_now(clock), name: 'now')
        kind_value = read_attribute(reading, :expiration_kind, :ttl_kind, :encoding,
                                    :expiry_encoding, :kind)
        kind = kind_value.nil? ? nil : normalize_kind(kind_value)

        remaining = read_attribute(reading, :ttl_remaining, :remaining_ttl, :remaining_seconds,
                                   :remaining, :ttl, :ttl_seconds)
        timestamp = read_attribute(reading, :expires_at, :expiration_at, :expiry_at, :deadline,
                                   :absolute_expiration, :expiration_timestamp, :expiration)
        observed_at = read_attribute(reading, :observed_at, :read_at, :clock_at, :at)
        permanent_flag = read_attribute(reading, :permanent, :permanent?)

        if kind == PERMANENT || permanent_flag == true || remaining == -1 || remaining == '-1'
          return permanent
        end

        if kind == ABSOLUTE || !timestamp.nil?
          absolute_value = timestamp || read_attribute(reading, :ttl, :expiration)
          raise MissingBasisError, 'absolute expiration requires a timestamp' if absolute_value.nil?

          return absolute(absolute_value)
        end

        if remaining.nil?
          raise MissingBasisError,
                'source read has no TTL remaining, absolute expiration, or permanent marker'
        end

        remaining_value = numeric(remaining, name: 'ttl_remaining')
        return permanent if remaining_value == -1

        relative(remaining_value, observed_at || current_time)
      end

      def self.numeric(value, name:)
        case value
        when Numeric
          value
        when Time
          value.to_i
        when String
          Integer(value, 10)
        when nil
          nil
        else
          raise ArgumentError, "#{name} must be numeric, got #{value.class}"
        end
      rescue ArgumentError, TypeError
        raise ArgumentError, "#{name} must be a numeric whole-second value, got #{value.inspect}"
      end

      def self.normalize_kind(value)
        return nil if value.nil?

        symbol = value.is_a?(Symbol) ? value : value.to_s.downcase.to_sym
        case symbol
        when RELATIVE, :seconds, :relative_seconds, :ttl
          RELATIVE
        when ABSOLUTE, :unix, :timestamp, :absolute_time
          ABSOLUTE
        when PERMANENT, :none, :forever, :no_expiry, :no_ttl
          PERMANENT
        else
          raise InvalidEncodingError, "unknown expiration encoding #{value.inspect}"
        end
      end

      def self.clock_now(clock)
        return Time.now.to_i if clock.nil?
        return clock.now if clock.respond_to?(:now)
        return clock.call if clock.respond_to?(:call)
        clock.to_i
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

      def permanent?
        kind == PERMANENT
      end

      def finite?
        !permanent?
      end

      def remaining_at(at)
        return nil if permanent?

        deadline - self.class.numeric(at, name: :at)
      end

      alias remaining_ttl_at remaining_at

      def expired?(at)
        remaining = remaining_at(at)
        !remaining.nil? && remaining <= 0
      end

      # Returns the wire encoding for this preserved deadline at a retry time.
      # Relative encodings are recalculated from the original deadline; the
      # initial remaining value is never reused.
      def wire_encoding_at(at, strategy: PRESERVE_STRATEGY)
        normalized_strategy = normalize_strategy(strategy)
        return WireEncoding.new(kind: PERMANENT, value: 0, deadline: nil, remaining: nil) if permanent?

        at_value = self.class.numeric(at, name: :at)
        remaining = deadline - at_value
        raise ExpiredError.new(deadline: deadline, at: at_value, remaining: remaining) if remaining <= 0

        case normalized_strategy
        when ABSOLUTE
          absolute_wire(remaining)
        when RELATIVE
          relative_wire(remaining)
        when PERMANENT
          WireEncoding.new(kind: PERMANENT, value: 0, deadline: deadline, remaining: remaining)
        when PROTOCOL_STRATEGY
          protocol_wire(remaining)
        else
          preserve_wire(remaining)
        end
      end

      def wire_ttl_at(at, strategy: PRESERVE_STRATEGY)
        wire_encoding_at(at, strategy: strategy).value
      end

      # Checks an actual outgoing TTL/expiration value against the preserved
      # source deadline at the same logical time.
      def verify_wire!(wire_value, at, strategy: PRESERVE_STRATEGY)
        expected = wire_ttl_at(at, strategy: strategy)
        return true if wire_value == expected

        raise ArgumentError,
              "outgoing expiration #{wire_value.inspect} does not match preserved deadline #{deadline} " \
              "at time #{at}; expected #{expected.inspect}"
      end

      def to_h
        { kind: kind, value: value, observed_at: observed_at, deadline: deadline }.freeze
      end

      private

      def validate!
        case kind
        when RELATIVE
          if observed_at.nil? || deadline.nil?
            raise InvalidEncodingError, 'relative expiration needs observed_at and deadline'
          end
          if deadline != observed_at + value
            raise InvalidEncodingError, 'relative deadline does not match observed_at plus remaining'
          end
        when ABSOLUTE
          raise InvalidEncodingError, 'absolute expiration deadline must equal its timestamp' if deadline != value
        when PERMANENT
          raise InvalidEncodingError, 'permanent expiration must encode as zero' unless value.zero?
        end
      end

      def normalize_strategy(strategy)
        return PRESERVE_STRATEGY if strategy.nil?

        normalized = strategy.is_a?(Symbol) ? strategy : strategy.to_s.downcase.to_sym
        normalized = PROTOCOL_STRATEGY if normalized == :auto
        return normalized if STRATEGIES.include?(normalized)

        raise InvalidEncodingError, "unknown wire strategy #{strategy.inspect}"
      end

      def relative_wire(remaining)
        WireEncoding.new(kind: RELATIVE, value: remaining.ceil, deadline: deadline, remaining: remaining)
      end

      def absolute_wire(remaining)
        WireEncoding.new(kind: ABSOLUTE, value: deadline.ceil, deadline: deadline, remaining: remaining)
      end

      def protocol_wire(remaining)
        relative_value = remaining.ceil
        if relative_value <= TtlSanitizer::MAX_ACCEPTABLE_EXPIRATION_INTERVAL
          relative_wire(remaining)
        else
          absolute_wire(remaining)
        end
      end

      def preserve_wire(remaining)
        return absolute_wire(remaining) if kind == ABSOLUTE

        protocol_wire(remaining)
      end
    end
  end
end
