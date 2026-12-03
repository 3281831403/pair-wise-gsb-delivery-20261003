# frozen_string_literal: true

module SQLite3
  # Reporting for the transaction lifecycle wrapper used by
  # {Database#transaction_with_result} and the block form of
  # {Database#transaction}.
  #
  # A transaction attempt is described by three independent axes so that a
  # connection pool can decide what to do with the connection without guessing
  # from an error message:
  #
  # - {Outcome#stage} names the step of the original request that failed:
  #   +:begin+, +:work+ (the block body), or +:commit+. It is +nil+ on success.
  # - {Outcome#cleanup} describes what the wrapper did after the failure:
  #   +:rolled_back+, +:rollback_not_required+, +:rollback_failed+,
  #   +:left_to_outer+, or +:state_unknown+. {Outcome#cleanup_error} carries
  #   the error raised by the cleanup attempt.
  # - {Outcome#disposition} is the fixed connection-reuse convention:
  #   +:reuse+ means the connection is known to be back in autocommit and may
  #   be returned to the pool; +:discard+ means the connection state is
  #   uncertain or cleanup failed and the pool must evict the connection;
  #   +:outer_transaction+ means the wrapper never owned the transaction and an
  #   outer caller still has unresolved work on the connection.
  #
  # The fixed discard convention for pools is {Outcome#discard_connection?}:
  # discard the connection exactly when it returns +true+. When the classic
  # block interface re-raises the original error, the same report is attached
  # to that error as +error.transaction_outcome+.
  module Transaction
    # The failure happened while issuing +BEGIN+. The wrapper never acquired
    # the transaction, so it must not roll back work owned by an outer caller.
    STAGE_BEGIN = :begin

    # The failure happened inside the block passed to the wrapper.
    STAGE_WORK = :work

    # The failure happened while issuing +COMMIT+. This is where deferred
    # constraints (for example +DEFERRABLE INITIALLY DEFERRED+ foreign keys)
    # are reported.
    STAGE_COMMIT = :commit

    # The wrapper issued +ROLLBACK+ and it succeeded.
    CLEANUP_ROLLED_BACK = :rolled_back

    # No transaction was active when cleanup ran (the failing closing call had
    # already ended the transaction); no +ROLLBACK+ was issued.
    CLEANUP_NOT_REQUIRED = :rollback_not_required

    # The wrapper issued +ROLLBACK+ but it raised; the connection state is
    # uncertain and the connection must be discarded.
    CLEANUP_ROLLBACK_FAILED = :rollback_failed

    # +BEGIN+ did not acquire a transaction (for example one was already open
    # on the connection); the outer owner remains responsible for it.
    CLEANUP_LEFT_TO_OUTER = :left_to_outer

    # The transaction state could not be determined after a +BEGIN+ failure.
    CLEANUP_STATE_UNKNOWN = :state_unknown

    # The connection is clean (autocommit) and may be reused by the pool.
    DISPOSITION_REUSE = :reuse

    # The connection must be closed or discarded by the pool.
    DISPOSITION_DISCARD = :discard

    # An outer transaction is still active and its owner must resolve it.
    DISPOSITION_OUTER = :outer_transaction

    # Immutable report separating the failure stage, the cleanup result, and
    # the connection reuse decision.
    class Outcome
      # @return [Symbol] +:committed+ or +:failed+
      attr_reader :status

      # @return [Symbol, nil] one of the STAGE_* constants when {#failed?}
      attr_reader :stage

      # @return [Exception, nil] the original error from the failing stage
      attr_reader :error

      # @return [Object] the block result on success
      attr_reader :value

      # @return [Symbol, nil] one of the CLEANUP_* constants describing cleanup
      attr_reader :cleanup

      # @return [Exception, nil] the error raised by the cleanup rollback
      attr_reader :cleanup_error

      # @return [Boolean] whether this wrapper's own +BEGIN+ acquired the
      # transaction and therefore owns the cleanup
      attr_reader :owned_transaction

      # @return [Boolean, nil] the observed transaction-active state at the end
      # of the attempt, when known
      attr_reader :transaction_active

      # @return [Symbol] one of the DISPOSITION_* constants
      attr_reader :disposition

      def initialize(status:, stage: nil, error: nil, value: nil, cleanup: nil,
                     cleanup_error: nil, owned_transaction: true,
                     transaction_active: nil, disposition: DISPOSITION_REUSE)
        @status = status
        @stage = stage
        @error = error
        @value = value
        @cleanup = cleanup
        @cleanup_error = cleanup_error
        @owned_transaction = owned_transaction
        @transaction_active = transaction_active
        @disposition = disposition
      end

      # @param value [Object] the block result
      # @return [Outcome]
      def self.committed(value)
        new(status: :committed, value: value, transaction_active: false,
            disposition: DISPOSITION_REUSE)
      end

      # @return [Outcome]
      def self.failed(stage:, error:, cleanup:, disposition:, cleanup_error: nil,
                      owned_transaction: true, transaction_active: nil)
        new(status: :failed, stage: stage, error: error, cleanup: cleanup,
            cleanup_error: cleanup_error, owned_transaction: owned_transaction,
            transaction_active: transaction_active, disposition: disposition)
      end

      # @return [Boolean]
      def committed?
        @status == :committed
      end

      # @return [Boolean]
      def failed?
        !committed?
      end

      # The fixed pool convention: +true+ means the connection must not be
      # returned to the pool and should be closed or discarded.
      #
      # @return [Boolean]
      def discard_connection?
        @disposition == DISPOSITION_DISCARD
      end

      # @return [Boolean] alias for {#discard_connection?}
      def must_discard_connection?
        discard_connection?
      end

      # @return [Boolean] the connection is known to be clean and reusable
      def reusable?
        @disposition == DISPOSITION_REUSE
      end

      # @return [Boolean] the unresolved transaction belongs to an outer caller
      def outer_transaction?
        @disposition == DISPOSITION_OUTER
      end

      # @return [Boolean]
      def rolled_back?
        @cleanup == CLEANUP_ROLLED_BACK
      end

      # @return [Boolean]
      def rollback_failed?
        @cleanup == CLEANUP_ROLLBACK_FAILED
      end

      # Attach this report to the primary error so exception-style callers,
      # such as connection pools rescuing {SQLite3::Exception}, can apply the
      # same discard convention.
      #
      # @param error [Exception] the original primary error
      # @return [Exception] the same error, now responding to
      #   +#transaction_outcome+
      def attach_to(error)
        report = self
        error.define_singleton_method(:transaction_outcome) { report }
        error
      end
    end
  end
end
