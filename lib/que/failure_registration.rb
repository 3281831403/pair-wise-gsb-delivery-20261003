# frozen_string_literal: true

require 'time'

module Que
  # The result of trying to persist the failure of one particular execution of
  # a job. A job execution is identified by the job id, the run_at it was
  # claimed for, and the error_count that was stored on the row when it was
  # claimed. Those values are a stable description of the attempt, even if the
  # attempt's failure was written to the database but the response was lost.
  #
  # The conditional update used to register a failure only matches while the
  # row still describes that attempt. If another worker has already advanced
  # the row, the old attempt must not overwrite the newer worker's schedule.
  class FailureRegistration
    # The database record that identifies a single execution attempt.
    class Attempt
      attr_reader :job_id, :run_at, :error_count

      def initialize(job_id:, run_at:, error_count:)
        @job_id      = job_id
        @run_at      = FailureRegistration.normalize_run_at(run_at)
        @error_count = Integer(error_count)
        @attempt_id  = "#{job_id}:#{@run_at}:#{@error_count}"
        freeze
      end

      alias id job_id

      def attempt_id
        @attempt_id
      end

      def to_h
        {id: job_id, run_at: run_at, error_count: error_count}
      end

      alias identity to_h

      def ==(other)
        other.is_a?(Attempt) &&
          other.job_id == job_id &&
          other.run_at == run_at &&
          other.error_count == error_count
      end

      alias eql? ==

      def hash
        [job_id, run_at, error_count].hash
      end
    end

    # States describing what is known about the registration:
    #
    # * :unattempted      - no write has been tried yet.
    # * :applied          - the attempt's failure is present on the row.
    # * :not_applied      - the row still describes the original attempt, so a
    #                       compensating write is permitted.
    # * :unknown          - the write may or may not have committed, and a read
    #                       could not establish which. Recheck before writing.
    # * :superseded       - the row has moved on (another execution or worker),
    #                       so the old attempt must not write again.
    # * :resolved_elsewhere - the job was finished, expired, or deleted.
    FINAL_STATUSES = %i[applied superseded resolved_elsewhere].freeze

    attr_reader \
      :attempt,
      :status,
      :basis,
      :period,
      :original_error,
      :retry_at,
      :last_error_message,
      :last_error_backtrace,
      :expected_error_message,
      :expected_error_backtrace,
      :observed_run_at,
      :row,
      :write_error,
      :read_error

    alias state status
    alias next_run_at retry_at
    alias next_attempt_at retry_at
    alias retry_time retry_at
    alias error_reason last_error_message

    def initialize(job, period:, error: nil)
      attrs = job.que_attrs

      @attempt = Attempt.new(
        job_id:      attrs.fetch(:id),
        run_at:      attrs[:run_at],
        error_count: attrs.fetch(:error_count, 0),
      )

      @period            = period
      @original_error    = error
      @status            = :unattempted
      @basis             = :not_attempted
      @register_count    = 0
      @write_count       = 0
      @read_count        = 0
      @write_error       = nil
      @read_error        = nil

      @expected_error_message =
        error ? "#{error.class}: #{error.message}".slice(0, 500) : nil

      @expected_error_backtrace =
        error ? (error.backtrace || []).join("\n").slice(0, 10000) : nil
    end

    def register
      @register_count += 1

      case @status
      when :applied, :superseded, :resolved_elsewhere
        return self
      when :unknown
        # A previous write ended without a response. Re-read the row before
        # deciding whether a compensating write is still allowed.
        requery
        return self unless @status == :not_applied
      end

      write
      self
    end

    alias register_failure register
    alias compensate register

    # Re-read the row without attempting a write. This is safe to call any
    # number of times and leaves the identity of the original attempt intact.
    def requery
      @read_count += 1

      rows = Que.execute(:get_job_state, [attempt.job_id])
      classify_observed_row(rows.first)
    rescue StandardError => error
      raise unless self.class.io_error?(error)

      @read_error = error
      @status     = :unknown
      @basis      = :read_io_error
      self
    end

    alias recheck requery
    alias reload requery
    alias refresh requery

    def final?
      FINAL_STATUSES.include?(@status)
    end

    def applied?
      @status == :applied
    end

    alias confirmed? applied?
    alias registered? applied?

    def not_applied?
      @status == :not_applied
    end

    alias not_written? not_applied?
    alias can_compensate? not_applied?

    def unknown?
      @status == :unknown
    end

    alias ambiguous? unknown?
    alias pending? unknown?

    def superseded?
      @status == :superseded
    end

    alias stale? superseded?

    def resolved_elsewhere?
      @status == :resolved_elsewhere
    end

    def register_count
      @register_count
    end

    def write_count
      @write_count
    end

    def read_count
      @read_count
    end

    def error_class
      if original_error
        original_error.class
      elsif last_error_message
        last_error_message.split(': ', 2).first
      end
    end

    def job_id
      attempt.job_id
    end

    alias id job_id

    def attempt_id
      attempt.attempt_id
    end

    def identity
      attempt.identity
    end

    def error_message
      if original_error
        original_error.message
      elsif last_error_message
        parts = last_error_message.split(': ', 2)
        parts.length > 1 ? parts.last : last_error_message
      end
    end

    def error_backtrace
      last_error_backtrace
    end

    # A compact description intended for logs, diagnostics, and tests.
    def to_h
      {
        attempt:             attempt.to_h,
        attempt_id:          attempt.attempt_id,
        status:              status,
        basis:               basis,
        retry_at:            retry_at,
        observed_run_at:     observed_run_at,
        error_class:         error_class,
        error_message:       error_message,
        expected_error_message: expected_error_message,
        last_error_message:  last_error_message,
        last_error_backtrace: last_error_backtrace,
        register_count:      register_count,
        write_count:         write_count,
        read_count:          read_count,
      }
    end

    # The exception to raise when the caller must fall back to a compensating
    # registration attempt. The storage error, if any, is preserved as the
    # cause so that the original job error remains separate.
    def confirmation_error
      return @write_error if @write_error
      return @read_error if @read_error

      Que::Error.new(
        "Failure registration for job #{attempt.job_id} " \
        "(attempt #{attempt.attempt_id}) is #{status}",
      )
    end

    def self.build_attempt(job)
      attrs = job.que_attrs

      Attempt.new(
        job_id:      attrs.fetch(:id),
        run_at:      attrs[:run_at],
        error_count: attrs.fetch(:error_count, 0),
      )
    end

    def self.normalize_run_at(value)
      case value
      when nil
        nil
      when Time
        value.utc.iso8601(6)
      when String
        begin
          Time.parse(value).utc.iso8601(6)
        rescue ArgumentError
          value
        end
      else
        value.to_s
      end
    end

    def self.io_error?(error)
      return true if error.is_a?(IOError)
      return true if error.is_a?(SystemCallError)

      if defined?(::PG::Error) && error.is_a?(::PG::Error)
        error.class.name.end_with?('ConnectionBad', 'UnableToSend', 'SSLHandshakeError')
      else
        false
      end
    end

    private

    def write
      @write_count += 1
      @basis = :conditional_write

      rows =
        begin
          Que.execute(
            :set_error_if_current,
            [
              period,
              @expected_error_message,
              @expected_error_backtrace,
              attempt.job_id,
              attempt.error_count,
              attempt.run_at,
            ],
          )
        rescue StandardError => error
          raise unless self.class.io_error?(error)

          @write_error = error
          @basis       = :write_io_error

          # The write may have committed before the error was reported. Re-read
          # before allowing the fallback path to write again.
          return requery
        end

      if row = rows.first
        apply_returned_row(row)
      else
        # The conditional UPDATE matched nothing. Read the row to distinguish
        # a genuinely untouched attempt from a newer worker's schedule.
        requery
      end
    end

    def apply_returned_row(row)
      @row               = row
      @status            = :applied
      @basis             = :write_confirmed
      @retry_at          = row[:run_at]
      @observed_run_at   = row[:run_at]
      @last_error_message = row[:last_error_message]
      @last_error_backtrace = row[:last_error_backtrace]
    end

    def classify_observed_row(row)
      if row.nil?
        @status = :resolved_elsewhere
        @basis  = :row_not_found
        return @status
      end

      @row             = row
      @observed_run_at = row[:run_at]

      if row[:finished_at] || row[:expired_at]
        @status = :resolved_elsewhere
        @basis  = row[:expired_at] ? :job_expired : :job_finished
      else
        count = row[:error_count].to_i
        message = row[:last_error_message]

        if count == attempt.error_count + 1 && same_error?(message)
          @status              = :applied
          @basis               = :existing_registration
          @retry_at            = row[:run_at]
          @last_error_message  = message
          @last_error_backtrace = row[:last_error_backtrace]
        elsif count == attempt.error_count && same_run_at?(row[:run_at])
          @status = :not_applied
          @basis  = :original_attempt_state
        else
          @status = :superseded
          @basis  = :job_state_advanced
        end
      end

      @status
    end

    def same_error?(message)
      message == @expected_error_message
    end

    def same_run_at?(run_at)
      self.class.normalize_run_at(run_at) == attempt.run_at
    end
  end
end
