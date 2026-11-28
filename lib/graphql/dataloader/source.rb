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
        @dataloader = dataloader
        # Sources requested from inside `#fetch` while this Source is being resolved.
        # Used by the Dataloader to build wait edges for circular-dependency detection.
        @fetch_dependencies = []
      end

      # Records that the currently-running `#fetch` requested data from `dependency_source`.
      # Called by the Dataloader; not part of the public API.
      def note_dependency(dependency_source) # :nodoc:
        @fetch_dependencies << dependency_source unless @fetch_dependencies.last&.equal?(dependency_source)
        nil
      end

      # The most recently requested dependency Source that still has work pending, or `nil`.
      # Called by the Dataloader right before this Source's Fiber yields.
      def last_pending_dependency # :nodoc:
        while (dependency_source = @fetch_dependencies.last)
          return dependency_source if dependency_source.pending? || !dependency_source.results_complete?
          @fetch_dependencies.pop
        end
        nil
      end

      # True when every key ever handed to `#fetch` has a result stored.
      def results_complete? # :nodoc:
        @fetching.empty?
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
        iterations = 0
        while pending_result_keys.any? { |key| !@results.key?(key) }
          iterations += 1
          if iterations > MAX_ITERATIONS
            raise "#{self.class}#sync tried #{MAX_ITERATIONS} times to load pending keys (#{pending_result_keys}), but they still weren't loaded. There is likely a circular dependency#{@dataloader.fiber_limit ? " or `fiber_limit: #{@dataloader.fiber_limit}` is set too low" : ""}."
          end
          # While this source Fiber is paused, record what it's waiting on so the Dataloader
          # can detect a real circular dependency instead of confusing it with a temporary
          # shortage of source Fibers (possible when a `fiber_limit` is configured).
          @dataloader.begin_source_wait(self)
          begin
            @dataloader.yield(self)
          ensure
            @dataloader.clear_source_wait(self)
          end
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
        # Dependencies requested during the previous `#fetch` run have either resolved or are
        # tracked via wait edges; start fresh so only this run's requests are recorded.
        @fetch_dependencies.clear
        fetch_h = @pending
        @fetching.merge!(fetch_h)
        @pending = {}
        results = fetch(fetch_h.values)
        idx = 0

        fetch_h.each_key do |key|
          @results[key] = results[idx]
          @fetching.delete(key)
          idx += 1
        end
        nil
      rescue Dataloader::CircularDependencyError
        # A deadlock detected while fetching (e.g. this Source's `#fetch` looped back through
        # other Sources) must propagate, not be cached as a fetch result.
        raise
      rescue StandardError => error
        fetch_h.each_key { |key|
          @results[key] = error
          @fetching.delete(key)
        }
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

      attr_reader :pending, :results

      private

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
