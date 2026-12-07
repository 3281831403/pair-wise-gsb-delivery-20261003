# frozen_string_literal: true

class Redis
  module Commands
    module Transactions
      # Mark the start of a transaction block.
      #
      # @example With a block
      #   redis.multi do |multi|
      #     multi.set("key", "value")
      #     multi.incr("counter")
      #   end # => ["OK", 6]
      #
      # @yield [multi] the commands that are called inside this block are cached
      #   and written to the server upon returning from it
      # @yieldparam [Redis] multi `self`
      #
      # @return [Array<...>]
      #   - an array with replies
      #
      # @see #watch
      # @see #unwatch
      def multi
        synchronize do |client|
          registry = __watch_registry
          registry&.ensure_commit_allowed!

          begin
            result = client.multi do |raw_transaction|
              yield MultiConnection.new(raw_transaction, client: client)
            end
          rescue Redis::ConnectionError, ::RedisClient::ConnectionError => error
            registry&.connection_lost!(error)
            raise
          end

          registry&.after_multi(result)
          result
        end
      rescue ::RedisClient::Error => error
        # With sentinels, the client is a plain RedisClient that doesn't translate its own errors.
        Client.translate_error!(error)
      end

      # Watch the given keys to determine execution of the MULTI/EXEC block.
      #
      # Using a block is optional, but is necessary for thread-safety.
      #
      # An `#unwatch` is automatically issued if an exception is raised within the
      # block that is a subclass of StandardError and is not a ConnectionError.
      #
      # A WATCH block can be nested. When a nested block raises, the outer scope does not
      # silently lose its keys:
      #
      # * `on_error: :revalidate` (default) releases the keys added by the nested scope,
      #   re-watches the outer keys, and marks the outer scope as needing revalidation.
      #   A MULTI/pipeline is refused until the caller re-reads and calls
      #   `watch_state.revalidate!`.
      # * `on_error: :retain` keeps the nested keys watched. The outer scope stays valid,
      #   and `watch_state.inner.disposition` reports `:retained`.
      # * `on_error: :abort` releases all keys and marks the inner scope incomplete and the
      #   outer scope as needing revalidation. No commit is allowed.
      #
      # The policy can be set on a scope with `on_error:` (for its own block) and
      # `on_nested_error:` (as the default for scopes nested inside it).
      #
      # @example With a block
      #   redis.watch("key") do
      #     if redis.get("key") == "some value"
      #       redis.multi do |multi|
      #         multi.set("key", "other value")
      #         multi.incr("counter")
      #       end
      #     else
      #       redis.unwatch
      #     end
      #   end
      #     # => ["OK", 6]
      #
      # @example Inspecting a nested scope
      #   redis.watch("config") do
      #     config = redis.get("config")
      #     begin
      #       redis.watch("experiment", on_error: :retain) { raise "temporary failure" }
      #     rescue
      #       state = redis.watch_state
      #       state.inner.disposition      # => :retained
      #       state.keys                   # => ["config", "experiment"]
      #       state.commit_allowed?        # => true (both keys are still watched)
      #     end
      #   end
      #
      # @example Opting into a conservative stop
      #   redis.watch("config", on_nested_error: :abort) do
      #     config = redis.get("config")
      #     begin
      #       redis.watch("experiment") { raise "boom" }
      #     rescue
      #       state = redis.watch_state
      #       state.inner_incomplete?          # => true
      #       state.outer_needs_revalidation?  # => true
      #     end
      #   end
      #
      # @example Without a block
      #   redis.watch("key")
      #     # => "OK"
      #
      # @param [String, Array<String>] keys one or more keys to watch
      # @option options [Symbol] :on_error (:revalidate nested, :release outer) how this
      #   scope handles an exception from its own block (`:revalidate`, `:retain`, `:abort`)
      # @option options [Symbol] :on_nested_error (:revalidate) default policy for child
      #   scopes; accepts the same values
      # @option options [Boolean] :scope (false) yield/return a Redis::Watch::Scope instead
      #   of the client/"OK"
      # @return [Object] if using a block, returns the return value of the block
      # @return [String] if not using a block, returns `OK`
      #
      # @see #unwatch
      # @see #multi
      def watch(*keys, **options, &block)
        registry = __watch_registry
        return watch_legacy(*keys, &block) unless registry

        on_error = registry.normalize_mode(
          options[:on_error] || options[:if_error] || options[:error_policy] || options[:on_failure]
        )
        on_nested_error = registry.normalize_mode(
          options[:on_nested_error] || options[:nested_error] || options[:nested_on_error] ||
            options[:on_nested_failure] || options[:nested_policy]
        )
        return_scope = options[:scope] || options[:return_scope] || options[:details] ||
                       options[:as_scope] || options[:return_state]

        synchronize do |client|
          scope = registry.start_scope(
            keys,
            client,
            block: block_given?,
            on_error: on_error,
            on_nested_error: on_nested_error
          )

          begin
            res = client.call_v([:watch] + keys)
          rescue StandardError => error
            registry.watch_failed(scope, error)
            raise
          end
          registry.watch_succeeded(scope, client)

          unless block_given?
            return return_scope ? scope : res
          end

          begin
            result = return_scope ? yield(scope) : yield(self)
          rescue StandardError => error
            registry.block_failed(scope, error)
            raise
          else
            registry.block_succeeded(scope)
            result
          ensure
            registry.close_scope!(scope) unless scope.block_closed?
          end
        end
      rescue ::RedisClient::Error => error
        Client.translate_error!(error)
      end

      # Used by pipeline wrappers, which do not own a Redis-level watch registry and whose
      # existing WATCH behavior must stay untouched.
      def watch_legacy(*keys)
        synchronize do |client|
          res = client.call_v([:watch] + keys)

          if block_given?
            begin
              yield(self)
            rescue ConnectionError
              raise
            rescue StandardError
              unwatch
              raise
            end
          else
            res
          end
        end
      rescue ::RedisClient::Error => error
        Client.translate_error!(error)
      end

      # Forget about all watched keys.
      #
      # @return [String] `OK`
      #
      # @see #watch
      # @see #multi
      def unwatch
        result = send_command([:unwatch])
        __watch_registry&.after_unwatch!
        result
      end

      # Execute all commands issued after MULTI.
      #
      # Only call this method when `#multi` was called **without** a block.
      #
      # @return [nil, Array<...>]
      #   - when commands were not executed, `nil`
      #   - when commands were executed, an array with their replies
      #
      # @see #multi
      # @see #discard
      def exec
        registry = __watch_registry
        registry&.ensure_commit_allowed!
        result = send_command([:exec])
        registry&.after_exec(result)
        result
      end

      # Discard all commands issued after MULTI.
      #
      # @return [String] `"OK"`
      #
      # @see #multi
      # @see #exec
      def discard
        result = send_command([:discard])
        __watch_registry&.after_unwatch!
        result
      end

      private

      def __watch_registry
        return nil unless respond_to?(:watch_registry, true)

        watch_registry
      end
    end
  end
end
