# frozen_string_literal: true
#--
# typed: true

module GraphQL
  class Dataloader
    class Source
      # Called by [Dataloader](rdoc-ref:Dataloader) to prepare the [Source](rdoc-ref:Source)'s internal state
      def setup(dataloader) # :nodoc:
        # These keys have been requested but haven't been fetched yet
        @pending = {}
        # These keys have been passed to `fetch` but haven't been finished yet
        @fetching = {}
        # { key => result }
        @results = {}
        # { key => Integer }, the invalidation generation of each key.
        # `run_pending_keys` compares generations so a fetch which was already in flight
        # can't write a stale value into the cache after the key was invalidated.
        @invalidation_generation = 0
        @invalidation_keys = nil
        @dataloader = dataloader
      end

      attr_reader :dataloader

      # **Returns**
      #
      # - `Dataloader::Request` — a pending request for a value from `key`. Call `.load` on that object to wait for the result.
      #
      # :call-seq:
      #   request(value) -> Dataloader::Request
      def request(value)
        res_key = result_key_for(value)
        add_pending_key(res_key, value)
        Dataloader::Request.new(self, value)
      end

      # Implement this method to return a stable identifier if different
      # key objects should load the same data value.
      #
      # **Parameters**
      #
      # - `value` (`Object`) — A value passed to `.request` or `.load`, for which a value will be loaded
      #
      # **Returns**
      #
      # - `Object` — The key for tracking this pending data
      #
      # :call-seq:
      #   result_key_for(Object value) -> Object
      def result_key_for(value)
        value
      end

      # Implement this method if varying values given to [load](rdoc-ref:load) (etc) should be consolidated
      # or normalized before being handed off to your [fetch](rdoc-ref:fetch) implementation.
      #
      # This is different than [result_key_for](rdoc-ref:result_key_for) because _that_ method handles unification inside Dataloader's cache,
      # but this method changes the value passed into [fetch](rdoc-ref:fetch).
      #
      # **Parameters**
      #
      # - `value` (`Object`) — The value passed to [load](rdoc-ref:load), [load_all](rdoc-ref:load_all), [request](rdoc-ref:request), or [request_all](rdoc-ref:request_all)
      #
      # **Returns**
      #
      # - `Object` — The value given to [fetch](rdoc-ref:fetch)
      #
      # :call-seq:
      #   normalize_fetch_key(Object value) -> Object
      def normalize_fetch_key(value)
        value
      end

      # **Returns**
      #
      # - `Dataloader::Request` — a pending request for a values from `keys`. Call `.load` on that object to wait for the results.
      #
      # :call-seq:
      #   request_all(values) -> Dataloader::Request
      def request_all(values)
        values.each do |v|
          res_key = result_key_for(v)
          add_pending_key(res_key, v)
        end
        Dataloader::RequestAll.new(self, values)
      end

      # **Parameters**
      #
      # - `value` (`Object`) — A loading value which will be passed to [fetch](rdoc-ref:#fetch) if it isn't already in the internal cache.
      #
      # **Returns**
      #
      # - `Object` — The result from [fetch](rdoc-ref:#fetch) for `key`. If `key` hasn't been loaded yet, the Fiber will yield until it's loaded.
      #
      # :call-seq:
      #   load(Object value) -> Object
      def load(value)
        result_key = result_key_for(value)
        if @results.key?(result_key)
          result_for(result_key)
        else
          add_pending_key(result_key, value)
          sync([result_key])
          result_for(result_key)
        end
      end

      # **Parameters**
      #
      # - `values` (`Array<Object>`) — Loading keys which will be passed to `#fetch` (or read from the internal cache).
      #
      # **Returns**
      #
      # - `Object` — The result from [fetch](rdoc-ref:#fetch) for `keys`. If `keys` haven't been loaded yet, the Fiber will yield until they're loaded.
      #
      # :call-seq:
      #   load_all(Array[Object] values) -> Object
      def load_all(values)
        result_keys = []
        pending_keys = []
        values.each { |v|
          k = result_key_for(v)
          result_keys << k
          if add_pending_key(k, v)
            pending_keys << k
          end
        }

        if !pending_keys.empty?
          sync(pending_keys)
        end

        result_keys.map! { |k| result_for(k) }
        result_keys
      end

      # Subclasses must implement this method to return a value for each of `keys`
      #
      # **Parameters**
      #
      # - `keys` (`Array<Object>`) — keys passed to [load](rdoc-ref:#load), [load all](rdoc-ref:#load_all), [request](rdoc-ref:#request), or [request all](rdoc-ref:#request_all)
      #
      # **Returns**
      #
      # - `Array<Object>` — A loaded value for each of `keys`. The array must match one-for-one to the list of `keys`.
      #
      # :call-seq:
      #   fetch(Array[Object] keys) -> Array[Object]
      def fetch(keys)
        # somehow retrieve these from the backend
        raise "Implement `#{self.class}#fetch(#{keys.inspect}) to return a record for each of the keys"
      end

      MAX_ITERATIONS = 1000
      # Wait for a batch, if there's anything to batch.
      # Then run the batch and update the cache.
      #
      # **Returns**
      #
      # - `void`
      #
      # :call-seq:
      #   sync(pending_result_keys) -> void
      def sync(pending_result_keys)
        @dataloader.queue_pending_source(self) if pending?
        @dataloader.yield(self)
        iterations = 0
        while pending_result_keys.any? { |key| !@results.key?(key) }
          iterations += 1
          if iterations > MAX_ITERATIONS
            raise "#{self.class}#sync tried #{MAX_ITERATIONS} times to load pending keys (#{pending_result_keys}), but they still weren't loaded. There is likely a circular dependency#{@dataloader.fiber_limit ? " or `fiber_limit: #{@dataloader.fiber_limit}` is set too low" : ""}."
          end
          @dataloader.yield(self)
        end
        nil
      end

      # **Returns**
      #
      # - `Boolean` — True if this source has any pending requests for data.
      #
      # :call-seq:
      #   pending?() -> bool
      def pending?
        !@pending.empty?
      end

      # Add these key-value pairs to this source's cache
      # (future loads will use these merged values).
      #
      # **Parameters**
      #
      # - `new_results` (`Hash<Object => Object>`) — key-value pairs to cache in this source
      #
      # **Returns**
      #
      # - `void`
      #
      # :call-seq:
      #   merge(Hash[Object, Object] new_results) -> void
      def merge(new_results)
        new_results.each do |new_k, new_v|
          key = result_key_for(new_k)
          @results[key] = new_v
        end
        nil
      end

      # Called by [GraphQL::Dataloader](rdoc-ref:GraphQL::Dataloader) to resolve and pending requests to this source.
      #
      # **Returns**
      #
      # - `void`
      def run_pending_keys # :nodoc:
        @fetching.each_key { |k| @pending.delete(k) }
        return if @pending.empty?
        fetch_h = @pending
        @fetching.merge!(fetch_h)
        @pending = {}
        # Remember the invalidation generation before calling `fetch`. If a key is
        # invalidated while `fetch` is running, its (possibly stale) result must not
        # overwrite the fresher value which was loaded after the invalidation.
        fetch_generation = @invalidation_generation
        results = fetch(fetch_h.values)
        idx = 0
        refetch_keys = nil

        fetch_h.each_key do |key|
          if stale_fetch?(key, fetch_generation)
            # The key changed while `fetch` was running: throw this result away
            # and fetch it again, since some caller may still be waiting on it.
            (refetch_keys ||= []) << key
          else
            @results[key] = results[idx]
          end
          @fetching.delete(key)
          idx += 1
        end
        refetch(refetch_keys, fetch_h)
        nil
      rescue StandardError => error
        fetch_h.each_key { |key|
          if stale_fetch?(key, fetch_generation)
            (refetch_keys ||= []) << key
          else
            @results[key] = error
          end
          @fetching.delete(key)
        }
        refetch(refetch_keys, fetch_h)
      end

      # These arguments are given to `dataloader.with(source_class, ...)`. The object
      # returned from this method is used to de-duplicate batch loads under the hood
      # by using it as a Hash key.
      #
      # By default, the arguments are all put in an Array. To customize how this source's
      # batches are merged, override this method to return something else.
      #
      # For example, if you pass `ActiveRecord::Relation`s to `.with(...)`, you could override
      # this method to call `.to_sql` on them, thus merging `.load(...)` calls when they apply
      # to equivalent relations.
      #
      # **Parameters**
      #
      # - `batch_args` (`Array<Object>`)
      # - `batch_kwargs` (`Hash`)
      #
      # **Returns**
      #
      # - `Object`
      #
      # :call-seq:
      #   batch_key_for(Array[Object] *batch_args, Hash **batch_kwargs) -> Object
      def self.batch_key_for(*batch_args, **batch_kwargs)
        if batch_kwargs.any? # rubocop:disable Development/NoneWithoutBlockCop
          [*batch_args, **batch_kwargs]
        else
          batch_args
        end
      end

      # Clear any already-loaded objects for this source
      #
      # **Returns**
      #
      # - `void`
      #
      # :call-seq:
      #   clear_cache() -> void
      def clear_cache
        @results.clear
        nil
      end

      # Drop cached values for the given keys so they'll be fetched again on the next `.load(...)`.
      # Other keys in this source's cache are kept. If `keys` is `nil`, every cached value is
      # dropped (the same as [clear_cache](rdoc-ref:#clear_cache)).
      #
      # This is useful after a mutation writes data: the calling code can declare exactly which
      # keys it changed, so only those values (and anything derived from them) are reloaded while
      # unrelated cached values stay in place.
      #
      # Keys are compared using [result_key_for](rdoc-ref:#result_key_for), so you can pass either
      # the original value or the result key itself.
      #
      # **Parameters**
      #
      # - `keys` (`Array<Object>, nil`) — Keys to drop from the cache. `nil` drops every key.
      #
      # **Returns**
      #
      # - `Array<Object>` — The result keys which were actually removed from the cache.
      #
      # :call-seq:
      #   invalidate(Array[Object] | nil keys) -> Array[Object]
      def invalidate(keys = nil)
        if keys.nil?
          removed = @results.keys
          @results.clear
          # Any fetch which is already in flight is now stale:
          @fetching.each_key { |k| record_invalidation(k) } if @fetching
          removed
        else
          removed = []
          keys.each do |k|
            result_key = result_key_for(k)
            if @results.key?(result_key)
              @results.delete(result_key)
              removed << result_key
            end
            # Also discard a stale in-flight result for this key, if there is one.
            record_invalidation(result_key)
          end
          removed
        end
      end

      attr_reader :pending, :results

      private

      # Mark `result_key` as invalidated. Any `fetch` which is already in flight
      # for this key will skip writing its (possibly stale) result when it finishes.
      def record_invalidation(result_key)
        @invalidation_generation += 1
        (@invalidation_keys ||= {})[result_key] = @invalidation_generation
        nil
      end

      # True if `key` was invalidated after `fetch_generation` was captured.
      def stale_fetch?(key, fetch_generation)
        last_invalidation = @invalidation_keys && @invalidation_keys[key]
        !last_invalidation.nil? && last_invalidation > fetch_generation
      end

      # Put `keys` back in the pending list so that they'll be fetched again.
      # (They were invalidated while their first `fetch` was running.)
      def refetch(keys, fetch_h)
        if keys
          was_empty = @pending.empty?
          keys.each { |k| @pending[k] = fetch_h[k] }
          @dataloader.queue_pending_source(self) if was_empty
        end
        nil
      end

      def add_pending_key(result_key, value)
        return false if @results.key?(result_key)

        was_empty = @pending.empty?
        @pending[result_key] ||= normalize_fetch_key(value)
        @dataloader.queue_pending_source(self) if was_empty
        true
      end

      # Reads and returns the result for the key from the internal cache, or raises an error if the result was an error
      #
      # **Parameters**
      #
      # - `key` (`Object`) — key passed to [load](rdoc-ref:#load) or [load all](rdoc-ref:#load_all)
      #
      # **Returns**
      #
      # - `Object` — The result from [fetch](rdoc-ref:#fetch) for `key`.
      def result_for(key) # :nodoc:
        if !@results.key?(key)
          raise GraphQL::InvariantError, <<-ERR
Fetching result for a key on #{self.class} that hasn't been loaded yet (#{key.inspect}, loaded: #{@results.keys})

This key should have been loaded already. This is a bug in GraphQL::Dataloader, please report it on GitHub: https://github.com/rmosolgo/graphql-ruby/issues/new.
ERR
        end
        result = @results[key]
        if result.is_a?(StandardError)
          # Dup it because the rescuer may modify it.
          # (This happens for GraphQL::ExecutionErrors, at least)
          raise result.dup
        end

        result
      end
    end
  end
end
