# frozen_string_literal: true

class Redis
  module KeyspaceNotifications
    # Optional, connectionless archive of parsed notifications with explicit,
    # evidence-based correlation across the two classic families.
    #
    # A monitor subscribed to both keyspace and keyevent channels can observe one
    # underlying update more than once: the keyspace channel carries the event in
    # the payload, the keyevent channel carries the key, so the same update shows
    # up under two different wire shapes. Separately, the same key can legitimately
    # change twice in a row, producing two notifications whose text happens to be
    # identical. The transport gives no stable sequence number, so identical text
    # and proximity in time are NOT evidence that two observations are one update.
    #
    # The Archive therefore correlates only what an upstream explicitly marked as
    # one delivery: when two observations arrive with the same non-nil +delivery+
    # token within the same round they are grouped into a single correlated
    # {Entry} (the two-forms-of-one-update case), and that grouping records exactly
    # the evidence it rests on. An observation with no token, or whose token has no
    # sibling in the round, is never merged on textual grounds: it stays its own
    # {Entry} flagged as {Entry#correlation_unknown?} so the caller can see the
    # duplicate-looking record was never confirmed to be (nor denied being) the
    # same update.
    #
    # A round is one connected delivery context. Call {#begin_round} when a
    # connection is (re-)established: correlation evidence is scoped to a round, so
    # a token from before a reconnect can never be reused to merge observations on
    # the new connection — there is no shared source across that boundary. Each
    # round's entries remain queryable afterwards, so the separated results stay
    # independently traceable.
    #
    # The Archive changes nothing about normal per-subscription delivery: it is an
    # opt-in sink the application hands already-parsed {Notification} objects (or
    # raw channel/payload pairs) to, alongside whatever callbacks it already runs.
    # Keys and tokens are handled with the same BINARY (ASCII-8BIT) semantics as the
    # rest of the layer — a key containing raw delimiter bytes is just bytes here;
    # the Archive never re-parses or splits a key.
    class Archive
      # One frozen record of a single notification the Archive accepted.
      class Observation
        # @return [Integer] zero-based index of this observation within the archive
        # @return [Integer] the round the observation arrived in
        # @return [Notification] the parsed notification
        # @return [Array<String>] the declarations (subscribed patterns) that matched
        # @return [Object, nil] the upstream delivery token, frozen when a String
        attr_reader :sequence, :round, :notification, :declarations, :delivery

        # @api private
        def initialize(sequence:, round:, notification:, declarations:, delivery:)
          @sequence = sequence
          @round = round
          @notification = notification
          @declarations = declarations
          @delivery = Archive.freeze_value(delivery)
          freeze
        end

        # @return [Hash{Symbol => Object}] all fields as a hash
        def to_h
          {
            sequence: @sequence,
            round: @round,
            notification: @notification,
            declarations: @declarations,
            delivery: @delivery
          }
        end
      end

      # One traceable result: either a single confirmed update (possibly seen under
      # more than one family/shape) or an isolated observation that could not be
      # confirmed against a shared source. Returned snapshots are frozen value
      # objects; the Archive keeps its own mutable accumulator internally.
      class Entry
        # @return [Integer] stable, archive-unique identifier (the first
        #   observation's sequence)
        # @return [Integer] the round this entry belongs to
        # @return [Array<Observation>] every observation grouped here, in arrival order
        attr_reader :id, :round, :observations

        # @api private
        def initialize(id:, round:, observations:)
          @id = id
          @round = round
          @observations = observations
          freeze
        end

        # @return [Symbol] +:correlated+ when explicit upstream evidence grouped
        #   more than one observation here; +:marked+ for a lone observation that
        #   carried a token but found no sibling; +:unconfirmed+ for an
        #   observation with no token
        def status
          if @observations.length > 1
            :correlated
          elsif @observations.first.delivery.nil?
            :unconfirmed
          else
            :marked
          end
        end

        # @return [Boolean] whether several observations were proven (by a shared
        #   delivery token) to be one update
        def correlated?
          status == :correlated
        end

        # @return [Boolean] whether this is a single observation with no evidence
        #   either way — including a duplicate-looking record whose text matches
        #   another update but carries no corroboration
        def correlation_unknown?
          !correlated?
        end

        # @return [Object, nil] the shared delivery token the correlation rests on
        #   (nil for an unconfirmed entry)
        def delivery
          @observations.first.delivery
        end

        # @return [Array<Symbol>] the distinct families the observations came in as
        def families
          @observations.map { |observation| observation.notification.family }.uniq
        end

        # @return [Array<String>] the distinct declarations matched across observations
        def declarations
          @observations.flat_map(&:declarations).uniq
        end

        # @return [String] the affected key (BINARY encoded); every observation in a
        #   correlated entry refers to the same key
        def key
          @observations.first.notification.key
        end

        # The explicit evidence backing this entry, suitable for logging or
        # auditing: the correlation status, its basis, the token (if any), and the
        # observation sequences it ties together.
        #
        # @return [Hash{Symbol => Object}]
        def evidence
          {
            status: status,
            basis: correlated? ? :shared_delivery_token : :none,
            delivery: delivery,
            round: @round,
            sequences: @observations.map(&:sequence)
          }
        end

        # @return [Hash{Symbol => Object}] a serializable snapshot
        def to_h
          {
            id: @id,
            round: @round,
            status: status,
            delivery: delivery,
            families: families,
            declarations: declarations,
            key: key,
            evidence: evidence,
            observations: @observations.map(&:to_h)
          }
        end

        # @param other [Object]
        # @return [Boolean] whether +other+ is an Entry with equal contents
        def ==(other)
          other.is_a?(Entry) && id == other.id && round == other.round && observations == other.observations
        end
        alias eql? ==

        # @return [Integer]
        def hash
          [@id, @round, @observations].hash
        end
      end

      # @api private
      # Defensively freezes a value crossing the archive boundary. Strings are
      # copied (the caller's argument is never frozen in place); other immutable
      # values pass through.
      def self.freeze_value(value)
        case value
        when nil, Numeric, Symbol, true, false then value
        when String
          value.dup.freeze
        else
          value.freeze
        end
      end

      # Internal accumulator: entries keep accepting observations while a round is
      # open, so only the snapshots returned to callers are frozen.
      class MutableEntry
        attr_reader :id, :round, :observations

        def initialize(id:, round:)
          @id = id
          @round = round
          @observations = []
        end

        def snapshot
          Entry.new(id: @id, round: @round, observations: @observations.dup.freeze)
        end
      end

      def initialize
        @lock = Monitor.new
        @round = 0
        @sequence = 0
        # round => insertion index => MutableEntry; insertion order within a round
        # is what keeps each round's results independently traceable.
        @entries_by_round = [{}]
        # round => delivery token => Entry, the only correlation axis. Scoped to a
        # round so a pre-reconnect token never merges a post-reconnect observation.
        @by_delivery = [{}]
        # All observations in global arrival order.
        @observations = []
      end

      # Archive a parsed notification.
      #
      # @param notification [Notification] a notification from {Parser.parse}
      # @param delivery [Object, nil] an upstream token explicitly marking this
      #   notification as part of one delivery. Only observations sharing the same
      #   non-nil token within the current round are correlated; nil means there is
      #   no evidence and the observation stays independent regardless of its text
      # @param declarations [Array<String>, nil] the subscribed declarations
      #   (patterns) that matched. Defaults to the notification's own +pattern+
      # @return [Entry] the entry the observation was filed into
      # @raise [ArgumentError] when +notification+ is not a {Notification}
      def record(notification, delivery: nil, declarations: nil)
        unless notification.is_a?(Notification)
          raise ArgumentError, "expected a Redis::KeyspaceNotifications::Notification"
        end

        matched = normalize_declarations(notification, declarations)
        token = self.class.freeze_value(delivery)
        @lock.synchronize do
          sequence = @sequence
          @sequence += 1
          observation = Observation.new(
            sequence: sequence,
            round: @round,
            notification: notification,
            declarations: matched,
            delivery: token
          )
          @observations << observation

          mutable = entry_for(token, sequence)
          mutable.observations << observation
          mutable.snapshot
        end
      end

      # Parse a raw pub/sub message and archive it in one step — the convenience
      # form for a plain +psubscribe+ block. Uses the existing binary-safe
      # {Parser}; a message on a non-notification channel is ignored.
      #
      # @param channel [String] the channel the message arrived on
      # @param payload [String] the message payload
      # @param pattern [String, nil] the psubscribe pattern that matched
      # @param delivery [Object, nil] see {#record}
      # @param declarations [Array<String>, nil] see {#record}
      # @return [Entry, nil] the entry filed, or nil for a non-notification channel
      # @raise [ParseError] when a notification channel carries a malformed body
      def record_message(channel, payload, pattern: nil, delivery: nil, declarations: nil)
        notification = Parser.parse(channel, payload, pattern: pattern)
        return nil if notification.nil?

        record(notification, delivery: delivery, declarations: declarations)
      end

      # Open a new delivery context (call it after a connect/reconnect). Prior
      # rounds are retained and remain queryable, but their delivery tokens can no
      # longer correlate new observations: there is no shared source across the
      # connection boundary, so stale confirmation evidence is never extended.
      #
      # @return [Integer] the new round number
      def begin_round
        @lock.synchronize do
          @round += 1
          @entries_by_round << {}
          @by_delivery << {}
          @round
        end
      end

      # @return [Integer] the current round number (the first round is 0)
      def round
        @lock.synchronize { @round }
      end

      # @return [Array<Integer>] every round number that holds entries, in order
      def rounds
        @lock.synchronize do
          @entries_by_round.each_index.select { |index| !@entries_by_round[index].empty? }
        end
      end

      # The entries of one round (or the current round), in arrival order.
      #
      # @param number [Integer, nil] the round to read; defaults to the current round
      # @return [Array<Entry>]
      def entries(number = nil)
        @lock.synchronize do
          target = number.nil? ? @round : number
          bucket = @entries_by_round[target]
          raise ArgumentError, "unknown round #{number}" if bucket.nil?

          bucket.values.map(&:snapshot)
        end
      end

      # @return [Array<Entry>] every entry across every round, in round then
      #   arrival order
      def all_entries
        @lock.synchronize { @entries_by_round.flat_map { |bucket| bucket.values.map(&:snapshot) } }
      end

      # @return [Array<Observation>] every accepted observation, in global arrival order
      def observations
        @lock.synchronize { @observations.dup }
      end

      # @return [Integer] total observations accepted (each parsed notification
      #   counts once, including the members of a correlated entry)
      def observation_count
        @lock.synchronize { @observations.length }
      end

      # The number of distinct results: each entry counts once, so a correlated
      # pair of two-family observations contributes one while an unconfirmed
      # duplicate-looking observation contributes its own.
      #
      # @return [Integer]
      def entry_count
        @lock.synchronize { @entries_by_round.sum { |bucket| bucket.length } }
      end

      # Count of updates the evidence confirms. A correlated entry counts as one
      # confirmed update; lone observations (marked or unconfirmed) are not
      # confirmed updates.
      #
      # @return [Integer]
      def confirmed_update_count
        @lock.synchronize do
          @entries_by_round.sum { |bucket| bucket.values.count { |entry| entry.observations.length > 1 } }
        end
      end

      private

      # Called under @lock. Returns the entry the new observation belongs to,
      # creating it. A non-nil token joins the round's existing entry for that
      # token; nil and unseen tokens always start a fresh entry — text equality and
      # timing are deliberately never used to merge.
      def entry_for(token, sequence)
        bucket = @entries_by_round.fetch(@round)
        if !token.nil? && (existing = @by_delivery.fetch(@round)[token])
          existing
        else
          entry = MutableEntry.new(id: sequence, round: @round)
          index = bucket.length
          bucket[index] = entry
          @by_delivery.fetch(@round)[token] = entry unless token.nil?
          entry
        end
      end

      def normalize_declarations(notification, declarations)
        source = declarations.nil? ? [notification.pattern].compact : Array(declarations)
        source.map { |declaration| declaration.to_s.dup.b.freeze }.freeze
      end
    end
  end
end
