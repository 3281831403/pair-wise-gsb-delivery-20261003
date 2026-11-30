require 'spec_helper'

describe ::Kafka::TransactionManager do
  let!(:logger) { LOGGER }
  let!(:cluster) { double(:cluster) }
  let!(:transaction_coordinator) { double(:broker) }
  let!(:group_coordinator) { double(:broker) }

  let!(:manager) do
    described_class.new(logger: logger, cluster: cluster)
  end

  before do
    allow(cluster).to receive(:get_transaction_coordinator).and_return(
      transaction_coordinator
    )
    allow(cluster).to receive(:get_group_coordinator).and_return(
      group_coordinator
    )
    allow(transaction_coordinator).to receive(:init_producer_id).and_return(
      Kafka::Protocol::InitProducerIDResponse.new(
        error_code: 0,
        producer_id: 1234,
        producer_epoch: 1
      )
    )
  end

  describe '#init_producer_id' do
    let(:max_retries) { 2 }
    let!(:manager) do
      described_class.new(
        logger: logger, cluster: cluster, transactional: true,
        transactional_id: 'IDID', transactional_timeout: 600,
        max_retries: max_retries, retry_backoff: 0.5
      )
    end

    context 'coordinator is still loading' do
      let(:loading_response) do
        Kafka::Protocol::InitProducerIDResponse.new(error_code: 14, producer_id: -1, producer_epoch: -1)
      end
      let(:success_response) do
        Kafka::Protocol::InitProducerIDResponse.new(error_code: 0, producer_id: 1234, producer_epoch: 1)
      end

      it 'retries initialization before making the transaction ready' do
        expect(transaction_coordinator).to receive(:init_producer_id).ordered.and_return(loading_response)
        expect(manager).to receive(:sleep).with(0.5).ordered
        expect(transaction_coordinator).to receive(:init_producer_id).ordered.and_return(success_response)

        manager.init_transactions

        expect(manager.producer_id).to eq(1234)
        expect(manager.producer_epoch).to eq(1)
        expect(manager).to be_ready
      end

      it 'raises after the configured retries without accepting an invalid producer ID' do
        expect(transaction_coordinator).to receive(:init_producer_id).exactly(3).times.and_return(loading_response)
        expect(manager).to receive(:sleep).with(0.5).twice

        expect { manager.init_producer_id }.to raise_error(Kafka::CoordinatorLoadInProgress)
        expect(manager.producer_id).to eq(-1)
        expect(manager.producer_epoch).to eq(0)
      end

      it 'retries the same broker for a non-transactional idempotent producer' do
        manager = described_class.new(logger: logger, cluster: cluster, idempotent: true)
        expect(cluster).to receive(:get_transaction_coordinator).with(transactional_id: nil).once.and_return(transaction_coordinator)
        expect(transaction_coordinator).to receive(:init_producer_id).ordered.and_return(loading_response)
        expect(manager).to receive(:sleep).with(1).ordered
        expect(transaction_coordinator).to receive(:init_producer_id).ordered.and_return(success_response)

        manager.init_producer_id

        expect(manager.producer_id).to eq(1234)
        expect(manager.producer_epoch).to eq(1)
      end

      context 'retries are disabled' do
        let(:max_retries) { 0 }

        it 'raises immediately' do
          expect(transaction_coordinator).to receive(:init_producer_id).once.and_return(loading_response)
          expect(manager).not_to receive(:sleep)

          expect { manager.init_producer_id }.to raise_error(Kafka::CoordinatorLoadInProgress)
        end
      end
    end

    it 'does not retry fatal initialization errors' do
      response = Kafka::Protocol::InitProducerIDResponse.new(error_code: 50, producer_id: -1, producer_epoch: -1)
      expect(transaction_coordinator).to receive(:init_producer_id).once.and_return(response)
      expect(manager).not_to receive(:sleep)

      expect { manager.init_producer_id }.to raise_error(Kafka::InvalidTransactionTimeoutError)
    end

    context 'producer_id not exist' do
      it 'fetches producer information from transaction coordinator' do
        expect(transaction_coordinator).to receive(:init_producer_id).with(
          transactional_id: 'IDID',
          transactional_timeout: 600
        )
        manager.init_producer_id
        expect(manager.producer_id).to eql(1234)
        expect(manager.producer_epoch).to eql(1)
      end
    end

    context 'producer_id already exists' do
      before do
        manager.init_producer_id

        allow(transaction_coordinator).to receive(:init_producer_id).and_return(
          Kafka::Protocol::InitProducerIDResponse.new(
            error_code: 0,
            producer_id: 456,
            producer_epoch: 2
          )
        )
      end

      context 'without force option' do
        it 'does not updates producer info' do
          expect(transaction_coordinator).not_to receive(:init_producer_id)
          manager.init_producer_id
          expect(manager.producer_id).to eql(1234)
          expect(manager.producer_epoch).to eql(1)
        end
      end

      context 'with force option' do
        it 'reloads the producer information' do
          expect(transaction_coordinator).to receive(:init_producer_id).with(
            transactional_id: 'IDID',
            transactional_timeout: 600
          )
          manager.init_producer_id(true)
          expect(manager.producer_id).to eql(456)
          expect(manager.producer_epoch).to eql(2)
        end
      end
    end
  end

  describe '#next_sequence_for' do
    context 'topic not exist' do
      it 'returns 0' do
        expect(manager.next_sequence_for('hello', 10)).to eql(0)
      end
    end

    context 'partition not exist' do
      before do
        manager.update_sequence_for('hello', 0, 5)
      end

      it 'returns 0' do
        expect(manager.next_sequence_for('hello', 10)).to eql(0)
      end
    end

    context 'topic and partition exist' do
      before do
        manager.update_sequence_for('hello', 10, 8)
      end

      it 'returns current sequence' do
        expect(manager.next_sequence_for('hello', 10)).to eql(8)
      end
    end
  end

  describe '#add_partitions_to_transaction' do
    let(:max_retries) { 2 }
    let!(:manager) do
      described_class.new(
        logger: logger, cluster: cluster,
        transactional: true, transactional_id: '1234',
        max_retries: max_retries, retry_backoff: 0.5
      )
    end

    context 'the previous transaction is still completing' do
      let(:pending_response) do
        Kafka::Protocol::AddPartitionsToTxnResponse.new(errors: [
          Kafka::Protocol::AddPartitionsToTxnResponse::TopicPartitionsError.new(
            topic: 'hello',
            partitions: [Kafka::Protocol::AddPartitionsToTxnResponse::PartitionError.new(partition: 1, error_code: 51)]
          )
        ])
      end

      before do
        manager.init_transactions
        manager.begin_transaction
      end

      it 'retries without putting the transaction into an error state' do
        expect(transaction_coordinator).to receive(:add_partitions_to_txn).ordered.and_return(pending_response)
        expect(manager).to receive(:sleep).with(0.5).ordered
        expect(transaction_coordinator).to receive(:add_partitions_to_txn).ordered.and_return(
          success_add_partitions_to_txn_response('hello' => [1])
        )

        manager.add_partitions_to_transaction('hello' => [1])
        expect(manager).to be_in_transaction
        expect(manager).not_to be_error

        # Successfully added partitions must not be registered again.
        expect(transaction_coordinator).not_to receive(:add_partitions_to_txn)
        manager.add_partitions_to_transaction('hello' => [1])
      end

      it 'raises and marks the transaction as failed when retries are exhausted' do
        expect(transaction_coordinator).to receive(:add_partitions_to_txn).exactly(3).times.and_return(pending_response)
        expect(manager).to receive(:sleep).with(0.5).twice

        expect { manager.add_partitions_to_transaction('hello' => [1]) }.to raise_error(Kafka::ConcurrentTransactionError)
        expect(manager).to be_error
      end

      context 'retries are disabled' do
        let(:max_retries) { 0 }

        it 'raises immediately' do
          expect(transaction_coordinator).to receive(:add_partitions_to_txn).once.and_return(pending_response)
          expect(manager).not_to receive(:sleep)

          expect { manager.add_partitions_to_transaction('hello' => [1]) }.to raise_error(Kafka::ConcurrentTransactionError)
          expect(manager).to be_error
        end
      end

      it 'does not retry a fenced producer' do
        pending_response.errors.first.partitions[0] = Kafka::Protocol::AddPartitionsToTxnResponse::PartitionError.new(partition: 1, error_code: 47)
        expect(transaction_coordinator).to receive(:add_partitions_to_txn).once.and_return(pending_response)
        expect(manager).not_to receive(:sleep)

        expect { manager.add_partitions_to_transaction('hello' => [1]) }.to raise_error(Kafka::InvalidProducerEpochError)
        expect(manager).to be_error
      end
    end

    context 'no partitions in the transaction yet' do
      before do
        manager.init_transactions
        allow(transaction_coordinator).to receive(:add_partitions_to_txn).and_return(
          success_add_partitions_to_txn_response(
            'hello' => [1],
            'world' => [2]
          )
        )
      end

      it 'calls the partition coordinator to add all partitions' do
        expect(transaction_coordinator).to receive(:add_partitions_to_txn).with(
          transactional_id: '1234',
          producer_id: 1234,
          producer_epoch: 1,
          topics: {
            'hello' => [1],
            'world' => [2]
          }
        )
        manager.add_partitions_to_transaction(
          'hello' => [1],
          'world' => [2]
        )
      end
    end

    context 'some partitions are in the transaction' do
      before do
        manager.init_transactions
        allow(transaction_coordinator).to receive(:add_partitions_to_txn).and_return(
          success_add_partitions_to_txn_response(
            'hello' => [1],
            'world' => [2]
          )
        )
        manager.add_partitions_to_transaction(
          'hello' => [1],
          'world' => [2]
        )
        allow(transaction_coordinator).to receive(:add_partitions_to_txn).and_return(
          success_add_partitions_to_txn_response(
            'hello' => [3],
            'bye' => [4]
          )
        )
      end

      it 'calls the partition coordinator to add new partitions' do
        expect(transaction_coordinator).to receive(:add_partitions_to_txn).with(
          transactional_id: '1234',
          producer_id: 1234,
          producer_epoch: 1,
          topics: {
            'hello' => [3],
            'bye' => [4]
          }
        )
        manager.add_partitions_to_transaction(
          'hello' => [1, 3],
          'world' => [2],
          'bye' => [4]
        )
      end
    end

    context 'there are not new partitions in the transaction' do
      before do
        manager.init_transactions
        allow(transaction_coordinator).to receive(:add_partitions_to_txn).and_return(
          success_add_partitions_to_txn_response(
            'hello' => [1, 2],
            'world' => [2]
          )
        )
        manager.add_partitions_to_transaction(
          'hello' => [1, 2],
          'world' => [2]
        )
      end

      it 'does not calls the partition coordinator' do
        expect(transaction_coordinator).not_to receive(:add_partitions_to_txn)
        manager.add_partitions_to_transaction(
          'hello' => [1],
          'world' => [2]
        )
      end
    end

    context 'manager is not transactional' do
      let!(:manager) { described_class.new(logger: logger, cluster: cluster) }

      it 'raises exception' do
        expect do
          manager.add_partitions_to_transaction(
            'hello' => [1, 2, 3]
          )
        end.to raise_error(Kafka::InvalidTxnStateError, /please turn on transactional mode/i)
      end
    end
  end

  describe '#init_transactions' do
    let!(:manager) do
      described_class.new(
        logger: logger, cluster: cluster,
        transactional: true, transactional_id: 'IDID', transactional_timeout: 600
      )
    end

    it 'init producer information' do
      manager.init_transactions
      expect(manager.producer_id).to eql(1234)
      expect(manager.producer_epoch).to eql(1)
    end

    context 'current status is not initialize' do
      before do
        manager.init_transactions
        allow(transaction_coordinator).to receive(:init_producer_id).and_return(
          Kafka::Protocol::InitProducerIDResponse.new(
            error_code: 0,
            producer_id: 456,
            producer_epoch: 2
          )
        )
      end

      it 'does nothing' do
        manager.init_transactions
        expect(manager.producer_id).to eql(1234)
        expect(manager.producer_epoch).to eql(1)
      end
    end

    context 'the first transaction hits a temporary coordinator failure' do
      let!(:manager) do
        described_class.new(
          logger: logger, cluster: cluster,
          transactional: true, transactional_id: 'IDID', transactional_timeout: 600,
          max_retries: 2, retry_backoff: 0.5
        )
      end

      it 'retries the initial producer id allocation then reports the original error' do
        loading_response = Kafka::Protocol::InitProducerIDResponse.new(
          error_code: 14, producer_id: -1, producer_epoch: -1
        )
        success_response = Kafka::Protocol::InitProducerIDResponse.new(
          error_code: 0, producer_id: 1234, producer_epoch: 1
        )

        expect(transaction_coordinator).to receive(:init_producer_id).ordered.and_return(loading_response)
        expect(manager).to receive(:sleep).with(0.5).ordered
        expect(transaction_coordinator).to receive(:init_producer_id).ordered.and_return(success_response)

        manager.init_transactions

        expect(manager).to be_ready
        expect(manager.producer_id).to eql(1234)
      end

      it 'leaves the manager in error and re-raises once retries are exhausted' do
        loading_response = Kafka::Protocol::InitProducerIDResponse.new(
          error_code: 14, producer_id: -1, producer_epoch: -1
        )

        expect(transaction_coordinator).to receive(:init_producer_id).exactly(3).times.and_return(loading_response)
        expect(manager).to receive(:sleep).with(0.5).twice

        expect do
          manager.init_transactions
        end.to raise_error(Kafka::CoordinatorLoadInProgress)

        expect(manager.error?).to eql(true)
        expect(manager.producer_id).to eql(-1)
      end
    end

    context 'manager is not in transactional mode' do
      let!(:manager) do
        described_class.new(logger: logger, cluster: cluster)
      end

      it 'raises exception' do
        expect do
          manager.init_transactions
        end.to raise_error(Kafka::InvalidTxnStateError, /please turn on transactional mode/i)
      end

      it 'changes state to error' do
        begin
          manager.init_transactions
        rescue;
        end
        expect(manager.error?).to eql(true)
      end
    end
  end

  describe '#begin_transaction' do
    let!(:manager) do
      described_class.new(
        logger: logger, cluster: cluster,
        transactional: true, transactional_id: 'IDID', transactional_timeout: 600
      )
    end

    it 'changes state to init_transaction' do
      manager.init_transactions
      manager.begin_transaction
      expect(manager.in_transaction?).to eql(true)
    end

    context 'transaction already started' do
      before do
        manager.init_transactions
        manager.begin_transaction
      end

      it 'raises exception' do
        expect do
          manager.begin_transaction
        end.to raise_error(Kafka::InvalidTxnStateError, /transaction has already started/i)
      end

      it 'keeps the original transaction active' do
        begin
          manager.begin_transaction
        rescue Kafka::InvalidTxnStateError
        end

        expect(manager.in_transaction?).to eql(true)
        expect(manager.error?).to eql(false)
      end

      it 'does not reacquire the producer identity' do
        expect(transaction_coordinator).not_to receive(:init_producer_id)

        expect do
          manager.begin_transaction
        end.to raise_error(Kafka::InvalidTxnStateError)

        expect(manager.producer_id).to eql(1234)
        expect(manager.producer_epoch).to eql(1)
      end
    end

    context 'transaction is not initialized' do
      it 'raises exception' do
        expect do
          manager.begin_transaction
        end.to raise_error(Kafka::InvalidTxnStateError, /transaction is not ready/i)
      end

      it 'changes state to error' do
        begin
          manager.begin_transaction
        rescue;
        end
        expect(manager.error?).to eql(true)
      end
    end

    context 'manager is not in transactional mode' do
      let!(:manager) do
        described_class.new(logger: logger, cluster: cluster)
      end

      it 'raises exception' do
        expect do
          manager.begin_transaction
        end.to raise_error(Kafka::InvalidTxnStateError, /please turn on transactional mode/i)
      end

      it 'changes state to error' do
        begin
          manager.begin_transaction
        rescue;
        end
        expect(manager.error?).to eql(true)
      end
    end
  end

  describe '#abort_transaction' do
    let!(:manager) do
      described_class.new(
        logger: logger, cluster: cluster,
        transactional: true, transactional_id: 'IDID', transactional_timeout: 600
      )
    end

    before do
      allow(transaction_coordinator).to receive(:end_txn).and_return(
        Kafka::Protocol::EndTxnResposne.new(
          error_code: 0
        )
      )
    end

    context 'transaction is ready to abort' do
      before do
        manager.init_transactions
        manager.begin_transaction
      end

      it 'calls transaction coordinator to end TXN' do
        expect(transaction_coordinator).to receive(:end_txn).with(
          transactional_id: 'IDID',
          producer_id: 1234,
          producer_epoch: 1,
          transaction_result: false
        )
        manager.abort_transaction
        expect(manager.in_transaction?).to eql(false)
      end
    end

    context 'coordinator returns error' do
      before do
        manager.init_transactions
        manager.begin_transaction
        allow(transaction_coordinator).to receive(:end_txn).and_return(
          Kafka::Protocol::EndTxnResposne.new(
            error_code: 47
          )
        )
      end

      it 'raises exception' do
        expect do
          manager.abort_transaction
        end.to raise_error(Kafka::InvalidProducerEpochError)
      end

      it 'changes state to error' do
        begin
          manager.abort_transaction
        rescue;
        end
        expect(manager.error?).to eql(true)
      end
    end

    context 'manager is not in a transaction' do
      before do
        manager.init_transactions
      end

      it 'does not raise an exception' do
        expect { manager.abort_transaction }.not_to raise_error
      end

      it 'leaves transaction manager in ready state' do
        begin
          manager.abort_transaction
        rescue;
        end
        expect(manager.ready?).to eql(true)
      end
    end

    context 'manager is not in transactional mode' do
      let!(:manager) do
        described_class.new(logger: logger, cluster: cluster)
      end

      it 'raises exception' do
        expect do
          manager.abort_transaction
        end.to raise_error(Kafka::InvalidTxnStateError, /please turn on transactional mode/i)
      end

      it 'changes state to error' do
        begin
          manager.abort_transaction
        rescue;
        end
        expect(manager.error?).to eql(true)
      end
    end
  end

  describe '#commit_transaction' do
    let!(:manager) do
      described_class.new(
        logger: logger, cluster: cluster,
        transactional: true, transactional_id: 'IDID', transactional_timeout: 600
      )
    end

    before do
      allow(transaction_coordinator).to receive(:end_txn).and_return(
        Kafka::Protocol::EndTxnResposne.new(
          error_code: 0
        )
      )
    end

    context 'transaction is ready to commit' do
      before do
        manager.init_transactions
        manager.begin_transaction
      end

      it 'calls transaction coordinator to end TXN' do
        expect(transaction_coordinator).to receive(:end_txn).with(
          transactional_id: 'IDID',
          producer_id: 1234,
          producer_epoch: 1,
          transaction_result: true
        )
        manager.commit_transaction
        expect(manager.in_transaction?).to eql(false)
      end
    end

    context 'coordinator returns error' do
      before do
        manager.init_transactions
        manager.begin_transaction
        allow(transaction_coordinator).to receive(:end_txn).and_return(
          Kafka::Protocol::EndTxnResposne.new(
            error_code: 47
          )
        )
      end

      it 'raises exception' do
        expect do
          manager.commit_transaction
        end.to raise_error(Kafka::InvalidProducerEpochError)
      end

      it 'changes state to error' do
        begin
          manager.commit_transaction
        rescue;
        end
        expect(manager.error?).to eql(true)
      end
    end

    context 'manager is not in a transaction' do
      before do
        manager.init_transactions
      end

      it 'raises exception' do
        expect do
          manager.commit_transaction
        end.to raise_error(Kafka::InvalidTxnStateError, /transaction is not valid to commit/i)
      end

      it 'changes state to error' do
        begin
          manager.commit_transaction
        rescue;
        end
        expect(manager.error?).to eql(true)
      end
    end

    context 'manager is not in transactional mode' do
      let!(:manager) do
        described_class.new(logger: logger, cluster: cluster)
      end

      it 'raises exception' do
        expect do
          manager.commit_transaction
        end.to raise_error(Kafka::InvalidTxnStateError, /please turn on transactional mode/i)
      end

      it 'changes state to error' do
        begin
          manager.commit_transaction
        rescue;
        end
        expect(manager.error?).to eql(true)
      end
    end
  end

  describe '#close' do
    let!(:manager) do
      described_class.new(
        logger: logger, cluster: cluster,
        transactional: true, transactional_id: 'IDID', transactional_timeout: 600
      )
    end

    before do
      allow(transaction_coordinator).to receive(:end_txn).and_return(
        Kafka::Protocol::EndTxnResposne.new(
          error_code: 0
        )
      )
    end

    context 'currently in a transaction' do
      before do
        manager.init_transactions
        manager.begin_transaction
      end

      it 'aborts transaction' do
        expect(transaction_coordinator).to receive(:end_txn).with(
          transactional_id: 'IDID',
          producer_id: 1234,
          producer_epoch: 1,
          transaction_result: false
        )
        manager.close
        expect(manager.in_transaction?).to eql(false)
      end
    end
  end

  describe 'repeated begin on a live transaction' do
    let!(:manager) do
      described_class.new(
        logger: logger, cluster: cluster,
        transactional: true, transactional_id: 'IDID', transactional_timeout: 600
      )
    end

    let!(:end_txn_calls) { [] }

    before do
      allow(transaction_coordinator).to receive(:add_partitions_to_txn).and_return(
        success_add_partitions_to_txn_response('hello' => [1])
      )
      allow(transaction_coordinator).to receive(:end_txn) do |**args|
        end_txn_calls << args
        Kafka::Protocol::EndTxnResposne.new(error_code: 0)
      end

      manager.init_transactions
      manager.begin_transaction
      manager.add_partitions_to_transaction('hello' => [1])
    end

    it 'reports the ordering error without dropping the open transaction' do
      expect do
        manager.begin_transaction
      end.to raise_error(Kafka::InvalidTxnStateError, /transaction has already started/i)

      expect(manager.in_transaction?).to eql(true)
      expect(manager.error?).to eql(false)
    end

    it 'still allows the original transaction to produce' do
      begin
        manager.begin_transaction
      rescue Kafka::InvalidTxnStateError
      end

      expect { manager.add_partitions_to_transaction('hello' => [2]) }.not_to raise_error
      expect(manager.in_transaction?).to eql(true)
    end

    it 'sends exactly one end request for the original transaction when aborted' do
      begin
        manager.begin_transaction
      rescue Kafka::InvalidTxnStateError
      end

      expect(transaction_coordinator).not_to receive(:init_producer_id)
      manager.abort_transaction

      expect(end_txn_calls.length).to eql(1)
      expect(end_txn_calls.first).to eq(
        transactional_id: 'IDID',
        producer_id: 1234,
        producer_epoch: 1,
        transaction_result: false
      )
      expect(manager.in_transaction?).to eql(false)
      expect(manager.ready?).to eql(true)
    end
  end

  describe 'ending a transaction the coordinator did not confirm' do
    let!(:manager) do
      described_class.new(
        logger: logger, cluster: cluster,
        transactional: true, transactional_id: 'IDID', transactional_timeout: 600
      )
    end

    let!(:end_txn_calls) { [] }

    before do
      allow(transaction_coordinator).to receive(:add_partitions_to_txn).and_return(
        success_add_partitions_to_txn_response('hello' => [1])
      )

      manager.init_transactions
      manager.begin_transaction
      manager.add_partitions_to_transaction('hello' => [1])
    end

    it 'surfaces the unconfirmed abort and lets a retry finish it' do
      expect(transaction_coordinator).to receive(:end_txn) do |**args|
        end_txn_calls << args
        raise Kafka::ConnectionError, 'coordinator connection dropped'
      end

      expect { manager.abort_transaction }.to raise_error(Kafka::ConnectionError)
      expect(manager.error?).to eql(false)

      allow(transaction_coordinator).to receive(:end_txn) do |**args|
        end_txn_calls << args
        Kafka::Protocol::EndTxnResposne.new(error_code: 0)
      end
      expect(transaction_coordinator).not_to receive(:init_producer_id)

      manager.abort_transaction

      expect(end_txn_calls.length).to eql(2)
      expect(end_txn_calls.map { |c| c[:transaction_result] }).to eq([false, false])
      expect(end_txn_calls.map { |c| c[:producer_epoch] }).to eq([1, 1])
      expect(manager.ready?).to eql(true)
    end

    it 'rejects a new begin until the previous end is confirmed' do
      manager.update_sequence_for('hello', 1, 7)
      expect(transaction_coordinator).to receive(:end_txn).once do
        raise Kafka::RequestTimedOut
      end

      expect { manager.abort_transaction }.to raise_error(Kafka::RequestTimedOut)

      expect do
        manager.begin_transaction
      end.to raise_error(Kafka::InvalidTxnStateError, /previous transaction is still completing/i)

      # The old round still owns its producer identity, partitions and sequence.
      expect(manager.producer_id).to eql(1234)
      expect(manager.producer_epoch).to eql(1)
      expect(manager.next_sequence_for('hello', 1)).to eql(7)
      expect(manager.in_transaction?).to eql(false)
      expect(manager.ready?).to eql(false)

      # A new begin must not silently re-announce the old round's partitions.
      expect(transaction_coordinator).not_to receive(:add_partitions_to_txn)
    end

    it 'keeps a pending commit retriable with the original identity' do
      attempts = 0
      allow(transaction_coordinator).to receive(:end_txn) do |**args|
        attempts += 1
        raise Kafka::NetworkException if attempts == 1

        end_txn_calls << args
        Kafka::Protocol::EndTxnResposne.new(error_code: 0)
      end
      expect(transaction_coordinator).not_to receive(:init_producer_id)

      expect { manager.commit_transaction }.to raise_error(Kafka::NetworkException)
      expect(manager.error?).to eql(false)

      manager.commit_transaction

      expect(end_txn_calls.length).to eql(1)
      expect(end_txn_calls.first[:transaction_result]).to eql(true)
      expect(end_txn_calls.first[:producer_id]).to eql(1234)
      expect(manager.ready?).to eql(true)
    end
  end

  describe 'two transaction rounds after a repeated begin' do
    let!(:manager) do
      described_class.new(
        logger: logger, cluster: cluster,
        transactional: true, transactional_id: 'IDID', transactional_timeout: 600
      )
    end

    let!(:end_txn_calls) { [] }
    let!(:add_partition_calls) { [] }

    before do
      allow(transaction_coordinator).to receive(:add_partitions_to_txn) do |**args|
        add_partition_calls << args
        success_add_partitions_to_txn_response(args[:topics].keys.to_h { |topic| [topic, [1]] })
      end
      allow(transaction_coordinator).to receive(:end_txn) do |**args|
        end_txn_calls << args
        Kafka::Protocol::EndTxnResposne.new(error_code: 0)
      end

      manager.init_transactions
    end

    it 'aborts the first round and commits the second with fresh partition state' do
      manager.begin_transaction
      manager.add_partitions_to_transaction('hello' => [1])
      begin
        manager.begin_transaction
      rescue Kafka::InvalidTxnStateError
      end
      manager.abort_transaction

      manager.begin_transaction
      manager.add_partitions_to_transaction('hello' => [1])
      manager.commit_transaction

      expect(end_txn_calls.length).to eql(2)
      expect(end_txn_calls[0][:transaction_result]).to eql(false)
      expect(end_txn_calls[1][:transaction_result]).to eql(true)

      # Each round announces its partitions again: the abort cleared them.
      expect(add_partition_calls.length).to eql(2)
      expect(add_partition_calls.map { |c| c[:topics] }).to eq([{ 'hello' => [1] }, { 'hello' => [1] }])
      expect(manager.ready?).to eql(true)
    end
  end

  describe 'fatal produce errors during a transaction' do
    let!(:manager) do
      described_class.new(
        logger: logger, cluster: cluster,
        transactional: true, transactional_id: 'IDID', transactional_timeout: 600
      )
    end

    before do
      manager.init_transactions
      manager.begin_transaction
    end

    it 'moves to error and does not mask the failure as a successful abort' do
      manager.transaction_error!(Kafka::InvalidProducerEpochError.new('fenced'))

      expect(manager.error?).to eql(true)
      expect(manager.in_transaction?).to eql(false)

      expect do
        manager.abort_transaction
      end.to raise_error(Kafka::InvalidTxnStateError, /error state/i)
    end
  end

  describe '#send_offsets_to_txn' do
    let!(:manager) do
      described_class.new(
        logger: logger,
        cluster: cluster,
        transactional: true,
        transactional_id: 'IDID',
        transactional_timeout: 600
      )
    end

    context 'currently in transaction' do
      before do
        manager.init_transactions
        manager.begin_transaction
        allow(transaction_coordinator).to receive(:add_offsets_to_txn).and_return(
          Kafka::Protocol::AddOffsetsToTxnResponse.new(
            error_code: 0
          )
        )
        allow(group_coordinator).to receive(:txn_offset_commit).and_return(
          txn_offset_commit_response({
            'hello' => [1],
            'world' => [2]
          })
        )
      end

      it 'notifies transaction coordinator' do
        manager.send_offsets_to_txn(offsets: [1, 2], group_id: 1)
        expect(transaction_coordinator).to have_received(:add_offsets_to_txn)
        expect(group_coordinator).to have_received(:txn_offset_commit)
      end
    end

    context 'transaction coordinator returns error' do
      before do
        manager.init_transactions
        manager.begin_transaction
        allow(transaction_coordinator).to receive(:add_offsets_to_txn).and_return(
          Kafka::Protocol::AddOffsetsToTxnResponse.new(
            error_code: 47
          )
        )
      end

      it 'raises exception' do
        expect do
          manager.send_offsets_to_txn(offsets: [1, 2], group_id: 1)
        end.to raise_error(Kafka::InvalidProducerEpochError)
      end

      it 'changes state to error' do
        begin
          manager.send_offsets_to_txn(offsets: [1, 2], group_id: 1)
        rescue;
        end
        expect(manager.error?).to eql(true)
      end
    end

    context 'group coordinator returns error' do
      before do
        manager.init_transactions
        manager.begin_transaction
        allow(transaction_coordinator).to receive(:add_offsets_to_txn).and_return(
          Kafka::Protocol::AddOffsetsToTxnResponse.new(
            error_code: 0
          )
        )
        allow(group_coordinator).to receive(:txn_offset_commit).and_return(
          txn_offset_commit_response(
            { 'hello' => [1], 'world' => [2] },
            error_code: 47
          )
        )
      end

      it 'raises exception' do
        expect do
          manager.send_offsets_to_txn(offsets: [1, 2], group_id: 1)
        end.to raise_error(Kafka::InvalidProducerEpochError)
      end

      it 'changes state to error' do
        begin
          manager.send_offsets_to_txn(offsets: [1, 2], group_id: 1)
        rescue;
        end
        expect(manager.error?).to eql(true)
      end
    end
  end
end

def success_add_partitions_to_txn_response(topics)
  Kafka::Protocol::AddPartitionsToTxnResponse.new(
    errors: topics.map do |topic, partitions|
      Kafka::Protocol::AddPartitionsToTxnResponse::TopicPartitionsError.new(
        topic: topic,
        partitions: partitions.map do |partition|
          Kafka::Protocol::AddPartitionsToTxnResponse::PartitionError.new(
            partition: partition,
            error_code: 0
          )
        end
      )
    end
  )
end

def txn_offset_commit_response(topics, error_code: 0)
  Kafka::Protocol::TxnOffsetCommitResponse.new(
    errors: topics.map do |topic, partitions|
      Kafka::Protocol::TxnOffsetCommitResponse::TopicPartitionsError.new(
        topic: topic,
        partitions: partitions.map do |partition|
          Kafka::Protocol::TxnOffsetCommitResponse::PartitionError.new(
            partition: partition,
            error_code: error_code
          )
        end
      )
    end
  )
end
