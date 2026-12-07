# frozen_string_literal: true

class Redis
  # Client-side bookkeeping for WATCH scopes.
  #
  # WATCH is server session state: every key registered on the connection stays watched
  # until EXEC, DISCARD, UNWATCH or the connection itself goes away. Redis has no per-key
  # UNWATCH, so a nested scope that has to remove the keys it added must UNWATCH everything
  # and WATCH its ancestors again. That re-watch protects future changes only; a value read
  # before the gap cannot be assumed fresh, hence the `needs_revalidation?` state.
  #
  # This module is deliberately independent from the command implementations. The registry
  # records server-visible state transitions and is queried by Redis before a write path
  # (MULTI/pipeline) is allowed to use an old value.
  module Watch
    STATUS_WATCHING = :watching
    STATUS_ACTIVE = :active
    STATUS_COMPLETED = :completed
    STATUS_FAILED = :failed
    STATUS_RELEASED = :released
    STATUS_NEEDS_REVALIDATION = :needs_revalidation
    STATUS_INVALIDATED = :invalidated
    STATUS_ABORTED = :aborted
    STATUS_COMMITTED = :committed
    STATUS_CONFLICTED = :conflicted
    STATUS_NOT_WATCHED = :not_watched

    # What happened to the keys registered by one WATCH call.
    DISPOSITION_ACTIVE = :active
    DISPOSITION_RETAINED = :retained
    DISPOSITION_RELEASED = :released
    DISPOSITION_INVALIDATED = :invalidated
    DISPOSITION_NOT_WATCHED = :not_watched
    DISPOSITION_COMMITTED = :committed
    DISPOSITION_CONFLICTED = :conflicted

    class Scope
      attr_reader :keys, :depth, :parent, :children, :error
      attr_reader :status, :disposition, :diagnostics
      attr_reader :on_error, :on_nested_error
      attr_accessor :client, :added_keys, :retained_keys, :released_keys

      def initialize(keys, client:, parent: nil, on_error: nil, on_nested_error: nil)
        @keys = keys.freeze
        @added_keys = []
        @client = client
        @parent = parent
        @depth = parent ? parent.depth + 1 : 1
        @children = []
        @status = STATUS_WATCHING
        @disposition = DISPOSITION_ACTIVE
        @retained_keys = []
        @released_keys = []
        @diagnostics = {}
        @needs_revalidation = false
        @invalidated = false
        @incomplete = false
        @block_closed = false
        @on_error = on_error
        @on_nested_error = on_nested_error
        @revalidation_reason = nil
        @invalidation_reason = nil
        @abort_reason = nil
        parent.children << self if parent
      end

      def nested?
        !parent.nil?
      end

      def block_closed?
        @block_closed
      end

      def active?
        [STATUS_WATCHING, STATUS_ACTIVE, STATUS_COMPLETED].include?(status)
      end

      def watching?
        status == STATUS_WATCHING
      end

      def completed?
        status == STATUS_COMPLETED
      end

      def failed?
        status == STATUS_FAILED
      end

      def released?
        status == STATUS_RELEASED || disposition == DISPOSITION_RELEASED
      end

      def retained?
        disposition == DISPOSITION_RETAINED
      end

      def needs_revalidation?
        @needs_revalidation || invalidated?
      end
      alias revalidation_required? needs_revalidation?
      alias stale? needs_revalidation?

      def invalidated?
        @invalidated || status == STATUS_INVALIDATED
      end
      alias lost? invalidated?

      def aborted?
        status == STATUS_ABORTED
      end
      alias terminated? aborted?

      def incomplete?
        @incomplete
      end

      def commit_allowed?
        return false if needs_revalidation? || aborted? || invalidated?
        return false if status == STATUS_NOT_WATCHED

        true
      end
      alias commit_eligible? commit_allowed?
      alias protected? commit_allowed?

      def extended?
        retained_keys.any? || children.any?(&:retained?)
      end

      def state
        status
      end

      def phase
        status
      end

      # Values kept here are diagnostics only. Nothing in the registry reads them when
      # building or committing a transaction.
      def retain_for_diagnostics(value, key: nil)
        @diagnostics[key] = value
        value
      end

      def mark_watched!(added_keys)
        @added_keys = added_keys
        @status = STATUS_ACTIVE
        @disposition = DISPOSITION_ACTIVE
        self
      end

      def mark_completed!
        @status = STATUS_COMPLETED
        @disposition = DISPOSITION_RETAINED
        @block_closed = true
        self
      end

      def mark_closed!
        @block_closed = true
        self
      end

      def mark_failed!(error, disposition:, incomplete: true)
        @error = error
        @status = STATUS_FAILED
        @disposition = disposition
        @incomplete = incomplete
        self
      end

      def mark_retained!(keys)
        @status = STATUS_FAILED
        @disposition = DISPOSITION_RETAINED
        @retained_keys |= keys
        @incomplete = true
        self
      end

      def mark_released!(keys, error: nil, incomplete: true)
        @error ||= error
        @status = STATUS_FAILED
        @disposition = DISPOSITION_RELEASED
        @released_keys |= keys
        @incomplete = incomplete
        clear_constraints!
        self
      end

      def clear_constraints!
        @needs_revalidation = false
        @invalidated = false
        @aborted = false
        self
      end

      def mark_not_watched!(error)
        @error = error
        @status = STATUS_NOT_WATCHED
        @disposition = DISPOSITION_NOT_WATCHED
        self
      end

      def mark_needs_revalidation!(reason = nil)
        @status = STATUS_NEEDS_REVALIDATION
        @needs_revalidation = true
        @revalidation_reason = reason
        self
      end

      def mark_invalidated!(reason = nil)
        @status = STATUS_INVALIDATED
        @invalidated = true
        @needs_revalidation = true
        @invalidation_reason = reason
        @disposition = DISPOSITION_INVALIDATED
        self
      end

      def mark_aborted!(reason = nil)
        @status = STATUS_ABORTED
        @aborted = true
        @needs_revalidation = true
        @abort_reason = reason
        self
      end

      def mark_committed!(disposition)
        @status = STATUS_COMMITTED
        @disposition = disposition
        self
      end

      def mark_conflicted!
        @status = STATUS_CONFLICTED
        @disposition = DISPOSITION_CONFLICTED
        self
      end

      def mark_revalidated!(client)
        @client = client
        @status = STATUS_ACTIVE
        @disposition = DISPOSITION_ACTIVE
        @needs_revalidation = false
        @invalidated = false
        @aborted = false
        @released_keys |= added_keys
        self
      end

      def revalidation_reason
        @revalidation_reason || @invalidation_reason || @abort_reason
      end

      def stale_values
        @diagnostics
      end
      alias retained_values diagnostics

      def to_h
        {
          keys: keys,
          added_keys: added_keys,
          depth: depth,
          status: status,
          disposition: disposition,
          retained_keys: retained_keys,
          released_keys: released_keys,
          needs_revalidation: needs_revalidation?,
          invalidated: invalidated?,
          aborted: aborted?,
          incomplete: incomplete?,
          commit_allowed: commit_allowed?,
          error: error,
        }
      end

      def inspect
        "#<Redis::Watch::Scope depth=#{depth} keys=#{keys.inspect} status=#{status} " \
          "disposition=#{disposition} commit_allowed=#{commit_allowed?}>"
      end
    end

    class State
      attr_reader :scopes, :watched_keys, :inner, :records

      def initialize(registry: nil, root: nil, watched_keys: [])
        @registry = registry
        @root = root
        @scopes = []
        @watched_keys = watched_keys
        @inner = nil
        @records = {}
      end

      def add_scope(scope)
        @scopes << scope
        @inner = scope if scope.depth > 1
        @root = scope if scope.depth == 1
        scope
      end

      def root
        @root
      end
      alias root_scope root

      def current
        @scopes.reverse.find(&:active?) || @scopes.last
      end
      alias current_scope current

      def keys
        @watched_keys
      end
      alias watched_keys keys

      def status
        @root ? @root.status : :inactive
      end
      alias state status

      def active?
        @root ? @root.active? && @watched_keys.any? : false
      end
      alias watching? active?

      def needs_revalidation?
        @root ? @root.needs_revalidation? : false
      end
      alias revalidation_required? needs_revalidation?
      alias stale? needs_revalidation?

      def invalidated?
        @root ? @root.invalidated? : false
      end
      alias lost? invalidated?

      def aborted?
        @root ? @root.aborted? : false
      end
      alias terminated? aborted?

      def commit_allowed?
        @root ? @root.commit_allowed? : true
      end
      alias commit_eligible? commit_allowed?

      def inner_disposition
        @inner&.disposition
      end
      alias nested_disposition inner_disposition

      def disposition
        @inner ? @inner.disposition : @root&.disposition
      end

      def inner_incomplete?
        @inner ? @inner.incomplete? : false
      end
      alias inner_incomplete inner_incomplete?

      def outer_needs_revalidation?
        @root ? @root.needs_revalidation? : false
      end
      alias outer_needs_revalidation outer_needs_revalidation?

      def dispositions
        @scopes.each_with_object({}) do |scope, result|
          scope.keys.each { |key| result[key] = scope.disposition }
        end
      end

      def disposition_for(key)
        key = key.to_s
        @scopes.reverse_each do |scope|
          return scope.disposition if scope.keys.include?(key)
        end
        nil
      end

      def retained_keys
        @scopes.flat_map(&:retained_keys)
      end

      def released_keys
        @scopes.flat_map(&:released_keys)
      end

      def diagnostics
        @scopes.each_with_object({}) do |scope, result|
          result.merge!(scope.diagnostics) unless scope.diagnostics.empty?
        end
      end
      alias stale_values diagnostics
      alias retained_values diagnostics

      # Explicitly take responsibility for a fresh read. If a block is given it runs while
      # the original scope keys are watched again; only a successful block clears the
      # revalidation gate.
      def revalidate!(&block)
        raise Redis::WatchSecurityError, "There is no watch scope to revalidate" unless @registry

        @registry.revalidate(self, &block)
      end
      alias revalidate revalidate!
      alias rewatch! revalidate!
      alias restore! revalidate!

      def retain_for_diagnostics(value, key: nil)
        target = @root || @inner
        raise Redis::WatchSecurityError, "There is no watch scope for diagnostics" unless target

        target.retain_for_diagnostics(value, key: key)
      end

      def record(key, value)
        @records[key] = value
        value
      end

      def [](key)
        method = {
          status: :status,
          state: :status,
          keys: :keys,
          watched_keys: :watched_keys,
          inner: :inner,
          inner_disposition: :inner_disposition,
          needs_revalidation: :needs_revalidation?,
          revalidation_required: :needs_revalidation?,
          invalidated: :invalidated?,
          aborted: :aborted?,
          commit_allowed: :commit_allowed?,
          diagnostics: :diagnostics,
        }[key]
        return public_send(method) if method
        return @records[key] if @records.key?(key)

        nil
      end

      def to_h
        {
          status: status,
          keys: keys,
          inner: @inner,
          inner_disposition: inner_disposition,
          inner_incomplete: inner_incomplete?,
          needs_revalidation: needs_revalidation?,
          outer_needs_revalidation: outer_needs_revalidation?,
          invalidated: invalidated?,
          aborted: aborted?,
          commit_allowed: commit_allowed?,
          retained_keys: retained_keys,
          released_keys: released_keys,
          diagnostics: diagnostics,
        }
      end

      def inspect
        "#<Redis::Watch::State status=#{status} keys=#{keys.inspect} " \
          "needs_revalidation=#{needs_revalidation?} inner_disposition=#{inner_disposition.inspect}>"
      end
    end

    class Registry
      DEFAULT_NESTED_ERROR = :revalidate

      NESTED_ERROR_MODES = {
        retain: :retain,
        keep: :retain,
        preserve: :retain,
        extend: :retain,
        revalidate: :revalidate,
        restore: :revalidate,
        rewatch: :revalidate,
        reread: :revalidate,
        release: :revalidate,
        drop: :revalidate,
        invalidate: :revalidate,
        abort: :abort,
        terminate: :abort,
        conservative: :abort,
        stop: :abort,
        raise: :abort,
      }.freeze

      attr_reader :state

      def initialize(redis)
        @redis = redis
        @state = State.new(registry: self)
        @watched_keys = []
        @open_scopes = []
        @client = nil
      end

      def normalize_mode(value, default: nil)
        return default if value.nil?

        mode = NESTED_ERROR_MODES[value.to_sym] if value.respond_to?(:to_sym)
        raise ArgumentError, "unknown watch error policy: #{value.inspect}" unless mode

        mode
      end

      def start_scope(keys, client, block:, on_error: nil, on_nested_error: nil)
        keys = normalize_keys(keys)

        parent = open_parent || persistent_parent
        check_client!(client)
        if parent.nil?
          reset!
          @client = client
        end

        scope = Scope.new(
          keys,
          client: client,
          parent: parent,
          on_error: on_error,
          on_nested_error: on_nested_error || parent&.on_nested_error
        )
        @state.add_scope(scope)
        @open_scopes << scope if block
        scope
      end

      def watch_succeeded(scope, client)
        @client = client
        scope.added_keys = scope.keys - @watched_keys
        @watched_keys |= scope.keys
        @state.watched_keys.replace(@watched_keys)
        scope.mark_watched!(scope.added_keys)
      end

      def watch_failed(scope, error)
        if connection_error?(error)
          invalidate_all!(error)
        else
          scope.mark_not_watched!(error)
        end
        close_scope!(scope)
      end

      def block_succeeded(scope)
        scope.mark_completed!
        close_scope!(scope)
        if scope.parent && scope.parent.active?
          scope.parent.retained_keys |= scope.keys
        end
      end

      def block_failed(scope, error)
        if connection_error?(error)
          invalidate_all!(error)
          scope.mark_closed!
          return
        end

        if scope.nested?
          nested_block_failed(scope, error)
        else
          root_block_failed(scope, error)
        end
        scope.mark_closed!
      end

      def close_scope!(scope)
        @open_scopes.delete(scope)
        scope.mark_closed!
      end

      def check_client!(client = nil)
        return if client.nil?

        if @client && !@client.equal?(client)
          invalidate_all!("connection changed")
          @client = client
        else
          @client ||= client
        end
      end

      def ensure_commit_allowed!
        root = @state.root
        return unless root

        unless root.commit_allowed?
          reason = root.revalidation_reason || root.status
          error = Redis::WatchSecurityError.new(
            "WATCH scope for #{root.keys.inspect} cannot be committed (#{reason}); " \
            "re-read the values and call watch_state.revalidate! before writing",
            state: @state
          )
          raise error
        end
      end

      def after_multi(result)
        root = @state.root
        return unless root
        return unless @watched_keys.any? || root.active?

        if result.nil?
          mark_conflicted!
        else
          mark_committed!
        end
      end

      def after_exec(result)
        root = @state.root
        return unless root
        return unless @watched_keys.any? || root.active?

        if result.nil?
          mark_conflicted!
        else
          mark_committed!
        end
      end

      def after_unwatch!
        root = @state.root
        if root && ![STATUS_COMMITTED, STATUS_CONFLICTED].include?(root.status)
          root.mark_released!(@watched_keys, incomplete: false)
        end
        @watched_keys = []
        @state.watched_keys.replace(@watched_keys)
        @open_scopes.clear
      end

      def connection_lost!(error)
        invalidate_all!(error)
      end

      def revalidate(state = @state, &block)
        root = state.root
        raise Redis::WatchSecurityError, "There is no watch scope to revalidate" unless root

        @redis.__send__(:synchronize) do |client|
          check_client!(client)
          begin
            client.call_v([:unwatch])
          rescue ::RedisClient::Error, Redis::BaseConnectionError => error
            invalidate_all!(error)
            raise
          end

          begin
            client.call_v([:watch] + root.keys) unless root.keys.empty?
          rescue ::RedisClient::Error, Redis::BaseConnectionError => error
            invalidate_all!(error)
            raise
          end

          @watched_keys = root.keys.dup
          @state.watched_keys.replace(@watched_keys)
          result = yield(@redis) if block
          root.mark_revalidated!(client)
          @state.scopes.each do |scope|
            scope.released_keys |= scope.added_keys if scope.depth > 1 && !scope.block_closed?
          end
          result
        end
      rescue Redis::BaseError
        raise
      rescue ::RedisClient::Error => error
        Redis::Client.translate_error!(error)
      end

      private

      def normalize_keys(keys)
        keys.flatten.compact.map do |key|
          key.is_a?(String) ? key.dup.force_encoding(key.encoding).freeze : key.to_s.freeze
        end.uniq
      end

      def open_parent
        @open_scopes.last
      end

      def persistent_parent
        root = @state.root
        return nil unless root
        return nil if root.status == STATUS_COMMITTED || root.status == STATUS_CONFLICTED

        root
      end

      def nested_block_failed(scope, error)
        policy = normalize_mode(scope.on_error, default: scope.parent.on_nested_error)
        policy ||= DEFAULT_NESTED_ERROR

        case policy
        when :retain
          scope.mark_retained!(scope.keys)
          scope.parent.retained_keys |= scope.keys if scope.parent
        when :abort
          unwatch_quietly(scope.client)
          @watched_keys = []
          @state.watched_keys.replace(@watched_keys)
          scope.mark_failed!(error, disposition: DISPOSITION_RELEASED, incomplete: true)
          scope.released_keys |= scope.keys
          if scope.parent
            scope.parent.mark_aborted!(error)
            scope.parent.released_keys |= scope.keys
          end
          @state.record(
            :inner_incomplete,
            { keys: scope.keys, error: error, status: scope.status }
          )
          @state.record(
            :outer_needs_revalidation,
            { keys: scope.parent&.keys || [], error: error, reason: :aborted }
          )
        else
          # Nothing was added that can be removed independently of the outer keys.
          # The outer protection never had a gap, so the outer values are still valid.
          if scope.added_keys.empty?
            scope.mark_failed!(error, disposition: DISPOSITION_RELEASED, incomplete: true)
            scope.released_keys |= scope.keys
            return
          end

          cleanup_error = release_added_keys(scope)
          if cleanup_error
            invalidate_all!(cleanup_error)
          else
            scope.mark_failed!(error, disposition: DISPOSITION_RELEASED, incomplete: true)
            scope.released_keys |= scope.added_keys
            scope.parent.mark_needs_revalidation!(error) if scope.parent
          end
        end
      end

      def root_block_failed(scope, error)
        policy = normalize_mode(scope.on_error, default: :release)

        case policy
        when :retain
          scope.mark_retained!(scope.keys)
        when :abort
          unwatch_quietly(scope.client)
          @watched_keys = []
          @state.watched_keys.replace(@watched_keys)
          scope.mark_aborted!(error)
          scope.released_keys |= scope.keys
          @state.record(:inner_incomplete, { keys: scope.keys, error: error, status: scope.status })
          @state.record(
            :outer_needs_revalidation,
            { keys: scope.keys, error: error, reason: :aborted }
          )
        else
          unwatch_quietly(scope.client)
          @watched_keys = []
          @state.watched_keys.replace(@watched_keys)
          scope.mark_failed!(error, disposition: DISPOSITION_RELEASED, incomplete: true)
          scope.released_keys |= scope.keys
        end
      end

      def release_added_keys(scope)
        remaining = @watched_keys - scope.added_keys
        begin
          scope.client.call_v([:unwatch])
          scope.client.call_v([:watch] + remaining) unless remaining.empty?
        rescue ::RedisClient::Error, Redis::BaseError => error
          return error
        end

        @watched_keys = remaining
        @state.watched_keys.replace(@watched_keys)
        nil
      end

      def unwatch_quietly(client)
        client.call_v([:unwatch])
      rescue ::RedisClient::Error, Redis::BaseError
        nil
      end

      def invalidate_all!(reason)
        error = reason.is_a?(Exception) ? reason : nil
        @state.scopes.each do |scope|
          next if scope.status == STATUS_COMMITTED || scope.status == STATUS_CONFLICTED
          next if scope.status == STATUS_RELEASED && !scope.needs_revalidation?

          scope.mark_invalidated!(error || reason)
        end
        @state.record(:connection_invalidated, { reason: error || reason })
        @watched_keys = []
        @state.watched_keys.replace(@watched_keys)
      end

      def mark_committed!
        @state.scopes.each do |scope|
          next unless scope.keys.any?

          scope.mark_committed!(DISPOSITION_COMMITTED)
        end
        @watched_keys = []
        @state.watched_keys.replace(@watched_keys)
        @open_scopes.clear
      end

      def mark_conflicted!
        @state.scopes.each do |scope|
          scope.mark_conflicted!
        end
        @state.record(:conflicted, true)
        @watched_keys = []
        @state.watched_keys.replace(@watched_keys)
        @open_scopes.clear
      end

      def connection_error?(error)
        return true if error.is_a?(Redis::BaseConnectionError)
        return true if error.is_a?(::RedisClient::ConnectionError)

        false
      end

      def reset!
        @state = State.new(registry: self)
        @watched_keys = []
        @open_scopes = []
        @client = nil
      end
    end
  end
end
