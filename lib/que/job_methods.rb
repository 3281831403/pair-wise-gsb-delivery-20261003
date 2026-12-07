# frozen_string_literal: true

module Que
  SQL[:finish_job] =
    %{
      UPDATE public.que_jobs
      SET finished_at = now()
      WHERE id = $1::bigint
    }

  SQL[:expire_job] =
    %{
      UPDATE public.que_jobs
      SET error_count = error_count + 1,
          expired_at = now()
      WHERE id = $1::bigint
    }

  SQL[:destroy_job] =
    %{
      DELETE FROM public.que_jobs
      WHERE id = $1::bigint
    }

  SQL[:set_error] =
    %{
      UPDATE public.que_jobs
      SET error_count          = error_count + 1,
          run_at               = now() + $1::float * '1 second'::interval,
          last_error_message   = left($2::text, 500),
          last_error_backtrace = left($3::text, 10000)
      WHERE id = $4::bigint
    }

  # Register one attempt's failure only while the row still describes that
  # attempt. This makes a retried registration idempotent: if the first write
  # committed but its response was lost, the retry sees the updated error_count
  # (or the newer worker's schedule) and does not increment again.
  SQL[:set_error_if_current] =
    %{
      UPDATE public.que_jobs
      SET error_count          = error_count + 1,
          run_at               = now() + $1::float * '1 second'::interval,
          last_error_message   = left($2::text, 500),
          last_error_backtrace = left($3::text, 10000)
      WHERE id = $4::bigint
        AND error_count = $5::integer
        AND ($6::timestamptz IS NULL OR run_at = $6::timestamptz)
        AND finished_at IS NULL
        AND expired_at IS NULL
      RETURNING
        id,
        error_count,
        run_at,
        last_error_message,
        last_error_backtrace,
        finished_at,
        expired_at
    }

  SQL[:get_job_state] =
    %{
      SELECT
        id,
        error_count,
        run_at,
        last_error_message,
        last_error_backtrace,
        finished_at,
        expired_at
      FROM public.que_jobs
      WHERE id = $1::bigint
    }

  module JobMethods
    # Note that we delegate almost all methods to the result of the que_target
    # method, which could be one of a few things, depending on the circumstance.

    # Run the job with error handling and cleanup logic. Optionally support
    # overriding the args, because it's necessary when jobs are invoked from
    # ActiveJob.
    def _run(args: nil, kwargs: nil, reraise_errors: false)
      if args.nil? && que_target
        args = que_target.que_attrs.fetch(:args)
      end

      if kwargs.nil? && que_target
        kwargs = que_target.que_attrs.fetch(:kwargs)
      end

      run(*args, **kwargs)
      default_resolve_action if que_target && !que_target.que_resolved
    rescue => error
      raise error unless que_target

      que_target.que_error = error

      run_error_notifier =
        begin
          handle_error(error)
        rescue => error_2
          Que.notify_error(error_2, que_target.que_attrs)
          true
        end

      Que.notify_error(error, que_target.que_attrs) if run_error_notifier
      retry_in_default_interval(fallback: true) unless que_target.que_resolved

      raise error if reraise_errors
    end

    def log_level(elapsed)
      :debug
    end

    private

    # This method defines the object on which the various job helper methods are
    # acting. When using Que in the default configuration this will just be
    # self, but when using the Que adapter for ActiveJob it'll be the actual
    # underlying job object. When running an ActiveJob::Base subclass that
    # includes this module through a separate adapter this will be nil - hence,
    # the defensive coding in every method that no-ops if que_target is falsy.
    def que_target
      raise NotImplementedError
    end

    def resolve_que_setting(*args)
      return unless que_target

      que_target.class.resolve_que_setting(*args)
    end

    def default_resolve_action
      return unless que_target

      destroy
    end

    def expire
      return unless que_target

      if id = que_target.que_attrs[:id]
        Que.execute :expire_job, [id]
      end

      que_target.que_resolved = true
    end

    def finish
      return unless que_target

      if id = que_target.que_attrs[:id]
        Que.execute :finish_job, [id]
      end

      que_target.que_resolved = true
    end

    def error_count
      return 0 unless que_target

      count = que_target.que_attrs.fetch(:error_count)
      que_target.que_error ? count + 1 : count
    end

    # To be overridden in subclasses.
    def handle_error(error)
      return unless que_target

      max = resolve_que_setting(:maximum_retry_count)

      if max && error_count > max
        expire
      else
        retry_in_default_interval
      end
    end

    def retry_in_default_interval(fallback: false)
      return unless que_target

      retry_in(resolve_que_setting(:retry_interval, error_count), fallback: fallback)
    end

    # Explicitly check for the job id in these helpers, because it won't exist
    # if we're running synchronously.
    def retry_in(period, fallback: false)
      return unless que_target

      if id = que_target.que_attrs[:id]
        registration = que_target.que_failure_registration

        unless registration &&
               registration.attempt == FailureRegistration.build_attempt(que_target)
          registration =
            FailureRegistration.new(que_target, period: period, error: que_target.que_error)

          que_target.que_failure_registration = registration
        end

        registration.register

        if registration.final? || registration.register_count > 1 || fallback
          que_target.que_resolved = true
        elsif que_target.que_error
          # Leave the attempt unresolved so _run can make one compensating
          # registration under the same identity. The original job error stays
          # the error that is reported; storage trouble does not replace it.
        else
          # A manual retry (not part of error handling) has no fallback to
          # compensate its failed write, so surface the unconfirmed result.
          raise registration.confirmation_error
        end
      else
        que_target.que_resolved = true
      end

      true
    end

    def destroy
      return unless que_target

      if id = que_target.que_attrs[:id]
        Que.execute :destroy_job, [id]
      end

      que_target.que_resolved = true
    end
  end
end
