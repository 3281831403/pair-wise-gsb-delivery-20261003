# frozen_string_literal: true
require 'set'

module Excon
  module Middleware
    class Idempotent < Excon::Middleware::Base
      def self.valid_parameter_keys
        [
          :idempotent,
          :response_block_received_body, # set by excon during a response (see #error_call)
          :retries_remaining,
          :retry_errors,
          :retry_interval,
          :retry_limit
        ]
      end

      def request_call(datum)
        datum[:retries_remaining] ||= datum[:retry_limit]
        # no body has been handed to the :response_block for this attempt yet
        # (a redirect, say, may carry the previous response's flag over)
        datum.delete(:response_block_received_body)
        @stack.request_call(datum)
      end

      def error_call(datum)
        if datum[:idempotent]
          if datum.has_key?(:request_block)
            if datum[:request_block].respond_to?(:rewind)
              datum[:request_block].rewind
            else
              Excon.display_warning('Excon requests with a :request_block must implement #rewind in order to be :idempotent.')
              datum[:idempotent] = false
            end
          end
          if datum.has_key?(:response_block)
            if datum[:response_block].respond_to?(:rewind)
              # the block can start over, so a retry may hand it the body again
              datum[:response_block].rewind
            elsif datum[:response_block_received_body]
              # The block can't take back the bytes it was already handed, and
              # a retry would hand it the body again, so report the error as is.
              datum[:idempotent] = false
            end
          end
          if datum.has_key?(:pipeline)
            Excon.display_warning("Excon requests can not be :idempotent when pipelining.")
            datum[:idempotent] = false
          end
        end

        # only describes the attempt that just failed; don't retry it or report it
        datum.delete(:response_block_received_body)

        if datum[:idempotent] && datum[:retry_errors].any? {|ex| datum[:error].kind_of?(ex) } && datum[:retries_remaining] > 1

          sleep(datum[:retry_interval]) if datum[:retry_interval]

          # reduces remaining retries, reset connection, and restart request_call
          datum[:retries_remaining] -= 1
          connection = datum.delete(:connection)
          valid_keys = Set.new(connection.valid_request_keys(datum[:middlewares]))
          datum.select! {|key, _| valid_keys.include?(key) }
          connection.request(datum)
        else
          @stack.error_call(datum)
        end
      end
    end
  end
end
