# frozen_string_literal: true

require 'kafka/transaction_state_machine'

module Kafka
  class TransactionManager
    DEFAULT_TRANSACTION_TIMEOUT = 60 # 60 seconds
    TRANSACTION_RESULT_COMMIT = true
    TRANSACTION_RESULT_ABORT = false

    # Errors that only mean the coordinator has not settled the end request
    # yet; the transaction is still owned by this producer. The manager keeps
    # the transaction's finishing state so a repeated commit/abort can retry
    # the end request with the same producer id, epoch, partitions and
    # sequences. Any other error is fatal and follows the existing state
    # machine, which moves the manager to ERROR.
    RETRIABLE_END_TXN_ERRORS = [
      Kafka::CoordinatorLoadInProgress,
      Kafka::CoordinatorNotAvailable,
      Kafka::NotCoordinatorForGroup,
      Kafka::ConcurrentTransactionError,
      Kafka::RequestTimedOut,
      Kafka::NetworkException,
      Kafka::BrokerNotAvailable,
      Kafka::ReplicaNotAvailable,
      Kafka::NotEnoughReplicas,
      Kafka::NotEnoughReplicasAfterAppend,
      Kafka::ConnectionError,
    ].freeze

    attr_reader :producer_id, :producer_epoch, :transactional_id

    def initialize(
      cluster:,
      logger:,
      idempotent: false,
      transactional: false,
      transactional_id: nil,
      transactional_timeout: DEFAULT_TRANSACTION_TIMEOUT,
      max_retries: 2,
      retry_backoff: 1
    )
      @cluster = cluster
      @logger = TaggedLogger.new(logger)

      @transactional = transactional
      @transactional_id = transactional_id
      @transactional_timeout = transactional_timeout
      @max_retries = max_retries
      @retry_backoff = retry_backoff
      @transaction_state = Kafka::TransactionStateMachine.new(logger: logger)
      @transaction_partitions = {}

      # If transactional mode is enabled, idempotent must be enabled
      @idempotent = transactional || idempotent

      @producer_id = -1
      @producer_epoch = 0

      @sequences = {}
    end

    def idempotent?
      @idempotent == true
    end

    def transactional?
      @transactional == true && !@transactional_id.nil?
    end

    def init_producer_id(force = false)
      return if @producer_id >= 0 && !force

      attempts = 0
      coordinator = nil
      begin
        attempts += 1
        # Non-transactional producers choose a random broker. Retry on that same
        # broker so its in-progress producer ID allocation can finish.
        coordinator ||= transaction_coordinator
        response = coordinator.init_producer_id(
          transactional_id: @transactional_id,
          transactional_timeout: @transactional_timeout
        )
        Protocol.handle_error(response.error_code)
      rescue CoordinatorLoadInProgress
        # Kafka may still be allocating a producer ID block from the controller.
        raise if attempts > @max_retries

        @logger.warn "Producer ID initialization is still loading; retrying in #{@retry_backoff}s"
        sleep @retry_backoff
        retry
      end

      # Reset producer id
      @producer_id = response.producer_id
      @producer_epoch = response.producer_epoch

      # Reset sequence
      @sequences = {}

      @logger.debug "Current Producer ID is #{@producer_id} and Producer Epoch is #{@producer_epoch}"
    end

    def next_sequence_for(topic, partition)
      @sequences[topic] ||= {}
      @sequences[topic][partition] ||= 0
    end

    def update_sequence_for(topic, partition, sequence)
      @sequences[topic] ||= {}
      @sequences[topic][partition] = sequence
    end

    def init_transactions
      force_transactional!
      unless @transaction_state.uninitialized?
        @logger.warn("Transaction already initialized!")
        return
      end
      init_producer_id(true)
      @transaction_partitions = {}
      @transaction_state.transition_to!(TransactionStateMachine::READY)

      @logger.info "Transaction #{@transactional_id} is initialized, Producer ID: #{@producer_id} (Epoch #{@producer_epoch})"

      nil
    rescue
      @transaction_state.transition_to!(TransactionStateMachine::ERROR)
      raise
    end

    def add_partitions_to_transaction(topic_partitions)
      force_transactional!

      if @transaction_state.uninitialized?
        raise Kafka::InvalidTxnStateError, 'Transaction is uninitialized'
      end

      # Extract newly created partitions
      new_topic_partitions = {}
      topic_partitions.each do |topic, partitions|
        partitions.each do |partition|
          @transaction_partitions[topic] ||= {}
          if !@transaction_partitions[topic][partition]
            new_topic_partitions[topic] ||= []
            new_topic_partitions[topic] << partition

            @logger.info "Adding parition #{topic}/#{partition}  to transaction #{@transactional_id}, Producer ID: #{@producer_id} (Epoch #{@producer_epoch})"
          end
        end
      end

      unless new_topic_partitions.empty?
        attempts = 0
        begin
          attempts += 1
          response = transaction_coordinator.add_partitions_to_txn(
            transactional_id: @transactional_id,
            producer_id: @producer_id,
            producer_epoch: @producer_epoch,
            topics: new_topic_partitions
          )

          # Update added topic partitions
          response.errors.each do |tp|
            tp.partitions.each do |p|
              Protocol.handle_error(p.error_code)
              @transaction_partitions[tp.topic] ||= {}
              @transaction_partitions[tp.topic][p.partition] = true
            end
          end
        rescue ConcurrentTransactionError
          # The previous transaction may still be writing its commit/abort markers.
          raise if attempts > @max_retries

          @logger.warn "Previous transaction is still completing; retrying in #{@retry_backoff}s"
          sleep @retry_backoff
          retry
        end
      end

      nil
    rescue
      @transaction_state.transition_to!(TransactionStateMachine::ERROR)
      raise
    end

    def begin_transaction
      force_transactional_for_transaction!

      # A repeated begin is a caller ordering error, not a broker failure: the
      # first transaction is still open on the broker, keeps its partitions and
      # sequence numbers, and can still be produced to or aborted.
      if @transaction_state.in_transaction?
        raise Kafka::InvalidTxnStateError, 'Transaction has already started'
      end

      if @transaction_state.finishing_transaction?
        # The coordinator has not confirmed the end of the previous round yet,
        # so its producer id, sequence numbers and partitions are still owned.
        raise Kafka::InvalidTxnStateError, 'Previous transaction is still completing'
      end

      unless @transaction_state.ready?
        @transaction_state.transition_to!(TransactionStateMachine::ERROR)
        raise Kafka::InvalidTxnStateError, 'Transaction is not ready'
      end

      @transaction_state.transition_to!(TransactionStateMachine::IN_TRANSACTION)

      @logger.info "Begin transaction #{@transactional_id}, Producer ID: #{@producer_id} (Epoch #{@producer_epoch})"

      nil
    end

    def commit_transaction
      force_transactional_for_transaction!

      if @transaction_state.committing_transaction?
        # The previous commit was not acknowledged; retry the end request with
        # the same producer id and epoch instead of claiming success.
        @logger.warn "Transaction #{@transactional_id} is still being committed, retrying"
      elsif @transaction_state.in_transaction?
        @transaction_state.transition_to!(TransactionStateMachine::COMMITTING_TRANSACTION)

        @logger.info "Commiting transaction #{@transactional_id}, Producer ID: #{@producer_id} (Epoch #{@producer_epoch})"
      elsif @transaction_state.aborting_transaction?
        raise Kafka::InvalidTxnStateError, 'Transaction is being aborted'
      else
        @transaction_state.transition_to!(TransactionStateMachine::ERROR)
        raise Kafka::InvalidTxnStateError, 'Transaction is not valid to commit'
      end

      end_transaction(TRANSACTION_RESULT_COMMIT)

      @logger.info "Transaction #{@transactional_id} is committed, Producer ID: #{@producer_id} (Epoch #{@producer_epoch})"

      nil
    end

    def abort_transaction
      force_transactional_for_transaction!

      if @transaction_state.aborting_transaction?
        # The previous abort was not acknowledged; retry the end request with
        # the same producer id and epoch instead of silently reporting success.
        @logger.warn "Transaction #{@transactional_id} is still being aborted, retrying"
      elsif @transaction_state.in_transaction?
        @transaction_state.transition_to!(TransactionStateMachine::ABORTING_TRANSACTION)

        @logger.info "Aborting transaction #{@transactional_id}, Producer ID: #{@producer_id} (Epoch #{@producer_epoch})"
      elsif @transaction_state.committing_transaction?
        @logger.warn("Transaction is being committed")
        return
      elsif @transaction_state.error?
        # The transaction was already invalidated (e.g. a fatal produce error).
        # Do not pretend that aborting it succeeded.
        raise Kafka::InvalidTxnStateError, 'Transaction is in an error state'
      else
        @logger.warn('Aborting transaction that was never opened on brokers')
        return
      end

      end_transaction(TRANSACTION_RESULT_ABORT)

      @logger.info "Transaction #{@transactional_id} is aborted, Producer ID: #{@producer_id} (Epoch #{@producer_epoch})"

      nil
    end

    # Records a response or send error that definitively invalidates the
    # current transaction, so that later transaction calls fail per the
    # existing state machine instead of being retried as if nothing happened.
    def transaction_error!(error)
      @logger.error "Transaction #{@transactional_id} is no longer valid: #{error.class}: #{error.message}"

      @transaction_state.transition_to!(TransactionStateMachine::ERROR) unless @transaction_state.error?
    end

    def send_offsets_to_txn(offsets:, group_id:)
      force_transactional!

      unless @transaction_state.in_transaction?
        raise Kafka::InvalidTxnStateError, 'Transaction is not valid to send offsets'
      end

      add_response = transaction_coordinator.add_offsets_to_txn(
        transactional_id: @transactional_id,
        producer_id: @producer_id,
        producer_epoch: @producer_epoch,
        group_id: group_id
      )
      Protocol.handle_error(add_response.error_code)

      send_response = group_coordinator(group_id: group_id).txn_offset_commit(
        transactional_id: @transactional_id,
        group_id: group_id,
        producer_id: @producer_id,
        producer_epoch: @producer_epoch,
        offsets: offsets
      )
      send_response.errors.each do |tp|
        tp.partitions.each do |partition|
          Protocol.handle_error(partition.error_code)
        end
      end

      nil
    rescue
      @transaction_state.transition_to!(TransactionStateMachine::ERROR)
      raise
    end

    def in_transaction?
      @transaction_state.in_transaction?
    end

    def error?
      @transaction_state.error?
    end

    def ready?
      @transaction_state.ready?
    end

    def close
      if in_transaction?
        @logger.warn("Aborting pending transaction ...")
        abort_transaction
      elsif @transaction_state.aborting_transaction? || @transaction_state.committing_transaction?
        @logger.warn("Transaction is finishing. Sleeping until finish!")
        sleep 5
      end
    end

    private

    def force_transactional!
      unless transactional?
        raise Kafka::InvalidTxnStateError, 'Please turn on transactional mode to use transaction'
      end

      if @transactional_id.nil? || @transactional_id.empty?
        raise Kafka::InvalidTxnStateError, 'Please provide a transaction_id to use transactional mode'
      end
    end

    # Configuration errors are fatal for the manager, matching the historical
    # behaviour where a failed transaction call leaves it in the error state.
    def force_transactional_for_transaction!
      force_transactional!
    rescue
      @transaction_state.transition_to!(TransactionStateMachine::ERROR)
      raise
    end

    def transaction_coordinator
      @cluster.get_transaction_coordinator(
        transactional_id: @transactional_id
      )
    end

    def group_coordinator(group_id:)
      @cluster.get_group_coordinator(
        group_id: group_id
      )
    end

    def complete_transaction
      @transaction_state.transition_to!(TransactionStateMachine::READY)
      @transaction_partitions = {}
    end

    # Sends the single EndTxn request for the transaction that is currently
    # owned by this producer. Only a definitive coordinator answer completes
    # the round: retriable coordinator failures leave the state untouched so
    # that a repeated commit/abort retries with the same producer identity.
    def end_transaction(transaction_result)
      response = transaction_coordinator.end_txn(
        transactional_id: @transactional_id,
        producer_id: @producer_id,
        producer_epoch: @producer_epoch,
        transaction_result: transaction_result
      )
      Protocol.handle_error(response.error_code)

      complete_transaction
    rescue *RETRIABLE_END_TXN_ERRORS => e
      @logger.warn "Transaction #{@transactional_id} is still pending on the coordinator: #{e.class}: #{e.message}"

      raise
    rescue
      @transaction_state.transition_to!(TransactionStateMachine::ERROR)

      raise
    end
  end
end
