# frozen_string_literal: true
#--
# typed: true

module GraphQL
  class Dataloader
    class Source
      # An explicit, per-key result from {Source#fetch}.
      #
      # Return a {Source::Failure} (or use {Source#failure}) for a key whose value
      # couldn't be loaded, even when the rest of the batch succeeded.
      # Unlike raising an error from `#fetch` -- which fails the whole batch --
      # only fields that reference the failed key will receive the error.
      #
      # @example Returning a per-key failure from `#fetch`
      #   def fetch(keys)
      #     keys.map do |key|
      #       if key == 404
      #         GraphQL::Dataloader::Source::Failure.new(GraphQL::ExecutionError.new("Not found: #{key}"))
      #       else
      #         record_for(key)
      #       end
      #     end
      #   end
      class Failure
        # @return [Exception] The error to raise when this key's result is read
        attr_reader :error

        # @param error [Exception] the error associated with this key
        def initialize(error)
          unless error.is_a?(Exception)
            raise ArgumentError, "Source::Failure expects an Exception, got #{error.inspect}"
          end
          @error = error
        end
      end
    end
  end
end
