# frozen_string_literal: true

require "date"
require "http/retriable/errors"
require "http/retriable/delay_calculator"
require "openssl"

module HTTP
  # Retry logic for failed HTTP requests
  module Retriable
    # Request performing watchdog.
    # @api private
    class Performer
      # Exceptions we should retry
      RETRIABLE_ERRORS = [
        HTTP::TimeoutError,
        HTTP::ConnectionError,
        IO::EAGAINWaitReadable,
        Errno::ECONNRESET,
        Errno::ECONNREFUSED,
        Errno::EHOSTUNREACH,
        OpenSSL::SSL::SSLError,
        EOFError,
        IOError
      ].freeze

      # Create a new retry performer
      #
      # @param [#to_i] tries maximum number of attempts
      # @param [#call, #to_i, nil] delay delay between retries
      # @param [Array<Exception>] exceptions exception classes to retry
      # @param [Array<#to_i>, nil] retry_statuses status codes to retry
      # @param [#call] on_retry callback invoked on each retry
      # @param [#to_f] max_delay maximum delay between retries
      # @param [#call, nil] should_retry custom retry predicate
      # @param [#to_f, Time, #call, nil] deadline total time budget for all attempts
      # @param [#to_f, Time, #call, nil] deadline_at absolute monotonic deadline
      # @param [#call, nil] clock callable or object providing #now and optionally #sleep
      # @param [#call, nil] cancel callable returning true or a cancellation reason
      # @param [Object, nil] cancel_reason fallback reason for cancellation
      # @api private
      # @return [HTTP::Retriable::Performer]
      def initialize(tries: 5, delay: nil, exceptions: RETRIABLE_ERRORS, retry_statuses: nil,
                     on_retry: ->(*_args) {}, max_delay: Float::MAX, should_retry: nil,
                     deadline: nil, deadline_at: nil, expires_at: nil, max_time: nil,
                     max_duration: nil, total_timeout: nil, total_deadline: nil,
                     overall_deadline: nil, timeout: nil, max_elapsed_time: nil,
                     total_time: nil, time_budget: nil, clock: nil, timer: nil,
                     cancel: nil, cancel_if: nil, cancellation: nil, cancel_reason: nil,
                     on_cancel: nil, should_cancel: nil, cancelled: nil, canceled: nil,
                     cancel_token: nil, abort_if: nil, abort: nil)
        @exception_classes = exceptions
        @retry_statuses = retry_statuses
        @tries = tries.to_i
        @on_retry = on_retry
        @should_retry_proc = should_retry
        @delay_calculator = DelayCalculator.new(delay: delay, max_delay: max_delay)
        @deadline = first_present(deadline, max_time, max_duration, total_timeout,
                                  total_deadline, overall_deadline, timeout,
                                  max_elapsed_time, total_time, time_budget)
        @absolute_deadline = first_present(deadline_at, expires_at)
        @clock = first_present(clock, timer)
        cancel_value = first_present(cancel, cancel_if, cancellation, on_cancel,
                                     should_cancel, cancelled, canceled, cancel_token,
                                     abort_if, abort)
        @cancel_proc = build_cancel_proc(cancel_value)
        @cancel_classes = build_cancel_classes(cancel_value)
        @cancel_reason = cancel_reason
      end

      # Execute request with retry logic
      #
      # @see #initialize
      # @return [HTTP::Response]
      # @api private
      def perform(client, req, &block)
        @started_at = now
        @deadline_at = resolve_deadline(@started_at)
        @attempts = 0
        @waited = 0.0
        @last_error = nil
        @last_response = nil

        1.upto(Float::INFINITY) do |attempt| # infinite loop with index
          raise_if_deadline_exhausted!(req)

          err, res = try_request(&block)
          @attempts = attempt
          @last_error = err
          @last_response = res

          if retry_request?(req, err, res, attempt)
            retry_attempt(client, req, err, res, attempt)
          elsif err
            finish_attempt(client, err)
          elsif res
            return res
          end
        end
      end

      # Calculates delay between retries
      #
      # @param [Integer] iteration
      # @param [HTTP::Response, nil] response
      # @api private
      # @return [Numeric]
      def calculate_delay(iteration, response)
        @delay_calculator.call(iteration, response)
      end

      private

      # Returns the first non-nil value
      #
      # @api private
      # @return [Object, nil]
      def first_present(*values)
        values.find { |value| !value.nil? }
      end

      # Current monotonic time from the configured clock
      #
      # @api private
      # @return [Numeric]
      def now
        clock = @clock
        return Process.clock_gettime(Process::CLOCK_MONOTONIC) unless clock

        if clock.respond_to?(:now)
          clock.now
        elsif clock.respond_to?(:call)
          clock.call
        elsif clock.respond_to?(:time)
          clock.time
        elsif clock.respond_to?(:monotonic_time)
          clock.monotonic_time
        else
          Float(clock)
        end
      end

      # Resolves a configured deadline into an absolute monotonic timestamp
      #
      # @param [Numeric] started_at
      # @api private
      # @return [Numeric, nil]
      def resolve_deadline(started_at)
        return resolve_absolute_deadline(@absolute_deadline) if @absolute_deadline
        return nil if @deadline.nil?

        value = @deadline.respond_to?(:call) ? @deadline.call : @deadline
        value = value - Time.now if value.is_a?(Time)
        started_at + Float(value)
      end

      # Resolves an absolute deadline to the monotonic clock domain
      #
      # @param [Numeric, Time] value
      # @api private
      # @return [Numeric, nil]
      def resolve_absolute_deadline(value)
        value = value.call if value.respond_to?(:call)
        return now + (value - Time.now) if value.is_a?(Time)

        Float(value)
      end

      # Checks whether no more attempts may start
      #
      # @api private
      # @return [Boolean]
      def deadline_exhausted?
        !@deadline_at.nil? && now > @deadline_at
      end

      # Remaining time before the configured deadline
      #
      # @api private
      # @return [Numeric, nil]
      def remaining_time
        @deadline_at && (@deadline_at - now)
      end

      # Raises before starting an attempt when the deadline has elapsed
      #
      # @api private
      # @return [void]
      def raise_if_deadline_exhausted!(req)
        return unless deadline_exhausted?

        @last_response&.flush
        raise out_of_retries_error(req, @last_response, @last_error, @attempts,
                                   :deadline_exceeded)
      end

      # Builds the cancellation predicate from supported option shapes
      #
      # @param [Object, nil] value
      # @api private
      # @return [#call, nil]
      def build_cancel_proc(value)
        return nil if value.nil? || value.is_a?(Class)
        return value if value.respond_to?(:call)
        return -> { value ? true : nil } unless value.respond_to?(:cancelled?) ||
                                                value.respond_to?(:canceled?) ||
                                                value.respond_to?(:aborted?)

        lambda do
          if value.respond_to?(:cancelled?) && value.cancelled?
            true
          elsif value.respond_to?(:canceled?) && value.canceled?
            true
          elsif value.respond_to?(:aborted?) && value.aborted?
            true
          end
        end
      end

      # Builds exception classes treated as cancellation signals
      #
      # @param [Object, nil] value
      # @api private
      # @return [Array<Class>]
      def build_cancel_classes(value)
        value.is_a?(Class) && value <= Exception ? [value] : []
      end

      # Checks for a caller-requested cancellation
      #
      # @api private
      # @return [void]
      def check_cancellation!(req, err, res, attempt)
        return unless @cancel_proc

        begin
          signal = @cancel_proc.call
        rescue Exception => e # rubocop:disable Lint/RescueException
          raise_cancellation(req, err, res, attempt, e) if cancellation_exception?(e)

          raise
        end
        return unless signal

        raise_cancellation(req, err, res, attempt, signal)
      end

      # Raises an out-of-retries error describing a cancellation
      #
      # @api private
      # @return [void]
      def raise_cancellation(req, err, res, attempt, signal)
        reason = @cancel_reason || (signal == true ? :cancelled : signal)
        cause = signal if signal.is_a?(Exception)
        res&.flush
        raise out_of_retries_error(req, res, err, attempt, :cancelled, reason, cause)
      end

      # Checks whether an exception represents cancellation rather than a service error
      #
      # @param [Exception] exception
      # @api private
      # @return [Boolean]
      def cancellation_exception?(exception)
        return true if exception.is_a?(Interrupt)
        return true if @cancel_classes.any? { |klass| exception.is_a?(klass) }

        exception.class.name.to_s.match?(/Cancel|Abort|Interrupt/)
      end

      # Sleeps for the configured delay
      #
      # @param [Numeric] delay
      # @api private
      # @return [void]
      def wait(delay)
        clock = @clock
        if clock && clock.respond_to?(:sleep)
          clock.sleep(delay)
        else
          sleep(delay)
        end
      end

      # Sleeps for a retry delay, polling for cancellation when possible
      #
      # @api private
      # @return [void]
      def wait_for_delay(delay, req, err, res, attempt)
        return wait(delay) if delay <= 0 || !@cancel_proc
        return wait(delay) if @clock && @clock.respond_to?(:sleep)

        remaining = delay
        while remaining > 0
          check_cancellation!(req, err, res, attempt)
          slice = [remaining, 0.05].min
          wait(slice)
          remaining -= slice
          check_cancellation!(req, err, res, attempt)
        end
      end

      # Executes a single retry attempt
      #
      # @api private
      # @return [void]
      def retry_attempt(client, req, err, res, attempt)
        # Some servers support Keep-Alive on any response. Thus we should
        # flush response before retry, to avoid state error (when socket
        # has pending response data and we try to write new request).
        # Alternatively, as we don't need response body here at all, we
        # are going to close client, effectively closing underlying socket
        # and resetting client's state.
        wait_for_retry_or_raise(req, err, res, attempt)
      ensure
        client.close
      end

      # Closes client and raises the error
      #
      # @api private
      # @return [void]
      def finish_attempt(client, err)
        client.close
        raise err
      end

      # Attempts to execute the request block
      #
      # @api private
      # @return [Array]
      # rubocop:disable-next Lint/RescueException
      def try_request
        err, res = nil

        begin
          res = yield
        rescue Exception => e
          err = e
        end

        [err, res]
      end

      # Checks whether the request should be retried
      #
      # @api private
      # @return [Boolean]
      def retry_request?(req, err, res, attempt)
        if @should_retry_proc
          @should_retry_proc.call(req, err, res, attempt)
        elsif err
          retry_exception?(err)
        else
          retry_response?(res)
        end
      end

      # Checks whether the exception is retriable
      #
      # @api private
      # @return [Boolean]
      def retry_exception?(err)
        @exception_classes.any? { |e| err.is_a?(e) }
      end

      # Checks whether the response status warrants retry
      #
      # @api private
      # @return [Boolean]
      def retry_response?(res)
        return false unless @retry_statuses

        response_status = Integer(res.status)
        retry_matchers = [@retry_statuses].flatten

        retry_matchers.any? do |matcher|
          case matcher
          when Range then matcher.cover?(response_status)
          when Numeric then matcher == response_status
          else matcher.call(response_status)
          end
        end
      end

      # Waits for retry delay or raises if out of attempts
      #
      # @api private
      # @return [void]
      def wait_for_retry_or_raise(req, err, res, attempt)
        ensure_attempts_remaining!(req, err, res, attempt)
        check_cancellation!(req, err, res, attempt)
        delay = calculate_delay(attempt, res)
        ensure_deadline_allows_delay!(req, err, res, attempt, delay)
        invoke_on_retry!(req, err, res, attempt)
        wait_for_retry_delay!(delay, req, err, res, attempt)
        check_cancellation!(req, err, res, attempt)
      end

      # Stops retrying when all configured attempts have been used
      #
      # @api private
      # @return [void]
      def ensure_attempts_remaining!(req, err, res, attempt)
        return if attempt < @tries

        res&.flush
        raise out_of_retries_error(req, res, err, attempt, :out_of_retries)
      end

      # Stops retrying when the requested delay cannot fit before the deadline
      #
      # @api private
      # @return [void]
      def ensure_deadline_allows_delay!(req, err, res, attempt, delay)
        return unless @deadline_at && delay > remaining_time

        res&.flush
        raise out_of_retries_error(req, res, err, attempt, :deadline_exceeded)
      end

      # Invokes the on_retry callback and applies its cancellation result
      #
      # @api private
      # @return [void]
      def invoke_on_retry!(req, err, res, attempt)
        begin
          callback_result = @on_retry.call(req, err, res)
        rescue Exception => e # rubocop:disable Lint/RescueException
          raise_cancellation(req, err, res, attempt, e) if cancellation_exception?(e)

          raise
        end
        check_callback_cancellation!(req, err, res, attempt, callback_result)
      end

      # Waits for the retry delay, treating a cancelled wait as its own outcome
      #
      # @api private
      # @return [void]
      def wait_for_retry_delay!(delay, req, err, res, attempt)
        begin
          wait_for_delay(delay, req, err, res, attempt)
          @waited += delay
        rescue Exception => e # rubocop:disable Lint/RescueException
          raise_cancellation(req, err, res, attempt, e) if cancellation_exception?(e)

          raise
        end
      end

      # Checks whether an on_retry return value explicitly cancels the wait
      #
      # @api private
      # @return [void]
      def check_callback_cancellation!(req, err, res, attempt, callback_result)
        cancel_reason =
          if callback_result == false
            :cancelled
          elsif callback_result.is_a?(Hash) && callback_result.key?(:cancel)
            callback_result[:cancel]
          elsif %i[cancel cancelled canceled abort].include?(callback_result)
            callback_result
          end

        raise_cancellation(req, err, res, attempt, cancel_reason) if cancel_reason
      end

      # Builds OutOfRetriesError
      #
      # @param request [HTTP::Request]
      # @param response [HTTP::Response, nil]
      # @param exception [Exception, nil]
      # @api private
      # @return [HTTP::OutOfRetriesError]
      def out_of_retries_error(request, response, exception, attempts = nil,
                               reason = :out_of_retries, cancel_reason = nil, cause = nil)
        message = format("%s <%s> failed", String(request.verb).upcase, request.uri)

        message += " with #{response.status}" if response
        message += ":#{exception}" if exception
        message += " (deadline exceeded after #{attempts} #{attempts == 1 ? 'attempt' : 'attempts'})" if
          reason == :deadline_exceeded
        message += " (cancelled while waiting: #{cancel_reason.inspect})" if reason == :cancelled

        OutOfRetriesError.new(message).tap do |ex|
          ex.cause = cause || exception
          ex.response = response
          ex.attempts = attempts
          ex.reason = reason
          ex.cancel_reason = cancel_reason
          ex.elapsed = now - @started_at
          ex.waited = @waited
          ex.deadline = @deadline_at
        end
      end
    end
  end
end
