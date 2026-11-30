# frozen_string_literal: true

# Describes how a read_committed consumer has to deal with aborted transaction
# descriptors and transaction control records when a single fetch spans more
# than one aborted start point, and when the same data is re-fetched after a
# seek/pause/retry.
describe "read_committed transactional fetch" do
  let(:logger) { LOGGER }
  let(:topic) { "Hello" }

  let(:producer_one) { 100 }
  let(:producer_two) { 200 }

  # Builders ----------------------------------------------------------------

  def aborted(producer_id, first_offset)
    Kafka::Protocol::FetchResponse::AbortedTransaction.new(
      producer_id: producer_id,
      first_offset: first_offset
    )
  end

  def data_batch(producer_id:, first_offset:, records:, in_transaction: false,
                 is_control_batch: false, last_offset_delta: nil)
    Kafka::Protocol::RecordBatch.new(
      producer_id: producer_id,
      in_transaction: in_transaction,
      is_control_batch: is_control_batch,
      first_offset: first_offset,
      last_offset_delta: last_offset_delta || records.length - 1,
      records: records
    )
  end

  # A control batch carries a single control record whose key signals either a
  # committed ("\x00\x00\x00\x01") or an aborted ("\x00\x00\x00\x00") marker.
  def control_batch(producer_id:, first_offset:, aborted:)
    key = aborted ? "\x00\x00\x00\x00" : "\x00\x00\x00\x01"
    Kafka::Protocol::RecordBatch.new(
      producer_id: producer_id,
      in_transaction: true,
      is_control_batch: true,
      first_offset: first_offset,
      last_offset_delta: 0,
      records: [
        Kafka::Protocol::Record.new(
          is_control_record: true,
          key: key,
          value: nil,
          offset: first_offset
        )
      ]
    )
  end

  def record(value, offset)
    Kafka::Protocol::Record.new(value: value, offset: offset)
  end

  def fetched_partition(partition:, aborted_transactions:, messages:)
    Kafka::Protocol::FetchResponse::FetchedPartition.new(
      partition: partition,
      error_code: 0,
      highwater_mark_offset: 100,
      last_stable_offset: 100,
      aborted_transactions: aborted_transactions,
      messages: messages
    )
  end

  def generate(fetched_partition, offset = 0)
    Kafka::FetchedBatchGenerator.new(
      topic, fetched_partition, offset, logger: logger
    ).generate
  end

  # --------------------------------------------------------------------------
  # Partition one
  #
  # Two producers have aborted transactions starting at offsets 5 and 6. The
  # first batch that can actually be scanned starts at offset 8 and belongs to
  # the *second* producer, so both descriptors must already be active when that
  # batch is inspected even though only one descriptor is handled per batch in
  # the buggy implementation.
  # --------------------------------------------------------------------------
  let(:partition_one_first_response) do
    fetched_partition(
      partition: 0,
      aborted_transactions: [
        aborted(producer_one, 5),
        aborted(producer_two, 6)
      ],
      messages: [
        # First scannable batch: belongs to the second (aborted) producer.
        data_batch(
          producer_id: producer_two,
          in_transaction: true,
          first_offset: 8,
          records: [
            record("p2-aborted-a", 8),
            record("p2-aborted-b", 9)
          ]
        )
      ]
    )
  end

  # The second response carries the second producer's abort marker followed by a
  # brand new (committed) transaction from the very same producer. There is an
  # offset hole between the marker and the new transaction.
  let(:partition_one_second_response) do
    fetched_partition(
      partition: 0,
      # The broker only re-sends descriptors that are still open; the first
      # producer's range has already ended.
      aborted_transactions: [
        aborted(producer_two, 6)
      ],
      messages: [
        control_batch(producer_id: producer_two, first_offset: 10, aborted: true),
        # Same producer id, but a new transaction that must be delivered.
        data_batch(
          producer_id: producer_two,
          in_transaction: true,
          first_offset: 12,
          records: [record("p2-new-txn", 12)]
        ),
        # Offset 13 is a hole; a non-transactional batch lands at 14.
        data_batch(
          producer_id: -1,
          in_transaction: false,
          first_offset: 14,
          records: [record("p1-plain", 14)]
        )
      ]
    )
  end

  # --------------------------------------------------------------------------
  # Partition two reuses the same producer ids and overlapping offsets but has
  # its own descriptors and progress, so it must be filtered independently.
  # --------------------------------------------------------------------------
  let(:partition_two_first_response) do
    fetched_partition(
      partition: 1,
      aborted_transactions: [
        aborted(producer_one, 5),
        aborted(producer_two, 6)
      ],
      messages: [
        data_batch(
          producer_id: producer_one,
          in_transaction: true,
          first_offset: 5,
          records: [record("p1-aborted", 5)]
        ),
        data_batch(
          producer_id: producer_two,
          in_transaction: true,
          first_offset: 6,
          records: [
            record("p2-aborted-a", 6),
            record("p2-aborted-b", 7)
          ]
        ),
        control_batch(producer_id: producer_one, first_offset: 8, aborted: true)
      ]
    )
  end

  let(:partition_two_second_response) do
    fetched_partition(
      partition: 1,
      aborted_transactions: [
        aborted(producer_two, 6)
      ],
      messages: [
        data_batch(
          producer_id: producer_one,
          in_transaction: true,
          first_offset: 9,
          records: [record("p1-new-txn", 9)]
        ),
        # Hole at 10, then another committed batch at 11.
        data_batch(
          producer_id: -1,
          in_transaction: false,
          first_offset: 11,
          records: [record("p2-plain", 11)]
        )
      ]
    )
  end

  describe Kafka::FetchedBatchGenerator do
    context "first response spanning both aborted start points" do
      it "filters every aborted batch and only returns business data" do
        batch = generate(partition_one_first_response)

        expect(batch.partition).to eql(0)
        expect(batch.messages).to eql([])
        # The scan position still advances over the rejected in-transaction
        # batch even though nothing is delivered.
        expect(batch.last_offset).to eql(9)
      end

      it "keeps the second partition's state independent despite shared ids" do
        batch = generate(partition_two_first_response)

        expect(batch.partition).to eql(1)
        expect(batch.messages.map(&:value)).to eql([])
        expect(batch.last_offset).to eql(8)
      end
    end

    context "second response with abort marker and a following new transaction" do
      it "delivers the new transaction and plain data, advancing over the marker and hole" do
        batch = generate(partition_one_second_response)

        expect(batch.messages.map(&:value)).to eql(%w[p2-new-txn p1-plain])
        expect(batch.messages.map(&:offset)).to eql([12, 14])
        # Control records are never delivered but still move the scan position,
        # and the in-batch hole (offset 13) is reflected in the last offset.
        expect(batch.last_offset).to eql(14)
      end

      it "consumes partition two according to its own descriptors" do
        batch = generate(partition_two_second_response)

        expect(batch.messages.map(&:value)).to eql(%w[p1-new-txn p2-plain])
        expect(batch.messages.map(&:offset)).to eql([9, 11])
        expect(batch.last_offset).to eql(11)
      end
    end

    context "re-fetching from a middle position" do
      # What the broker would hand back if the consumer seeked back to offset 8
      # and scanned the whole region again in one response.
      let(:refetch_response) do
        fetched_partition(
          partition: 0,
          aborted_transactions: [
            aborted(producer_one, 5),
            aborted(producer_two, 6)
          ],
          messages: [
            data_batch(
              producer_id: producer_two,
              in_transaction: true,
              first_offset: 8,
              records: [
                record("p2-aborted-a", 8),
                record("p2-aborted-b", 9)
              ]
            ),
            control_batch(producer_id: producer_two, first_offset: 10, aborted: true),
            data_batch(
              producer_id: producer_two,
              in_transaction: true,
              first_offset: 12,
              records: [record("p2-new-txn", 12)]
            ),
            data_batch(
              producer_id: -1,
              in_transaction: false,
              first_offset: 14,
              records: [record("p1-plain", 14)]
            )
          ]
        )
      end

      it "rebuilds the same filtering conclusion from the broker descriptors" do
        batch = generate(refetch_response, 8)

        expect(batch.messages.map(&:value)).to eql(%w[p2-new-txn p1-plain])
        expect(batch.messages.map(&:offset)).to eql([12, 14])
        expect(batch.last_offset).to eql(14)
      end

      it "does not apply the finished aborted range to the new producer transaction on retry" do
        first = generate(partition_one_first_response)
        second = generate(partition_one_second_response)

        # A fresh generator (as created on every fetch after a pause/retry)
        # reaches the same result and never carries state over.
        retried = generate(partition_one_second_response)

        expect(first.messages).to eql([])
        expect(second.messages.map(&:value)).to eql(%w[p2-new-txn p1-plain])
        expect(retried.messages.map(&:value)).to eql(%w[p2-new-txn p1-plain])
      end
    end

    context "more descriptors arrive than there are batches to scan" do
      let(:response) do
        fetched_partition(
          partition: 0,
          aborted_transactions: [
            aborted(producer_one, 5),
            aborted(producer_two, 6),
            aborted(300, 7)
          ],
          messages: [
            data_batch(
              producer_id: 300,
              in_transaction: true,
              first_offset: 8,
              records: [record("p3-aborted", 8)]
            )
          ]
        )
      end

      it "activates every descriptor whose range has begun" do
        batch = generate(response)

        expect(batch.messages).to eql([])
        expect(batch.last_offset).to eql(8)
      end
    end

    context "a descriptor starts inside the current batch" do
      let(:response) do
        fetched_partition(
          partition: 0,
          aborted_transactions: [
            aborted(producer_two, 9)
          ],
          messages: [
            data_batch(
              producer_id: producer_two,
              in_transaction: true,
              first_offset: 8,
              records: [
                record("aborted-a", 8),
                record("aborted-b", 9)
              ]
            )
          ]
        )
      end

      it "rejects the whole in-transaction batch" do
        batch = generate(response)

        expect(batch.messages).to eql([])
        expect(batch.last_offset).to eql(9)
      end
    end
  end

  describe Kafka::Fetcher do
    let(:group) { double(:group, group_id: "123") }
    let(:instrumenter) { double(:instrumenter) }
    let(:logger) { Logger.new(StringIO.new) }
    let(:cluster) { double(:cluster) }

    let(:fetcher) do
      described_class.new(
        group: group,
        instrumenter: instrumenter,
        logger: logger,
        cluster: cluster,
        max_queue_size: 10
      )
    end

    before do
      allow(instrumenter).to receive(:instrument)
      # Keep the background thread from ever running.
      thread = double(:thread)
      allow(thread).to receive(:abort_on_exception=)
      allow(Thread).to receive(:new).and_return(thread)
    end

    def stub_fetch(batches)
      operation = double(:fetch_operation)
      allow(operation).to receive(:fetch_from_partition)
      allow(operation).to receive(:execute).and_return(batches)
      stub_operation_class(operation)
    end

    def stub_operation_class(operation)
      fake_class = Class.new do
        define_singleton_method(:new) { |**| operation }
      end
      stub_const("Kafka::FetchOperation", fake_class)
    end

    it "advances the next fetch offset over control records and in-batch holes for both partitions" do
      partition_one_first = generate(partition_one_first_response)
      partition_one_second = generate(partition_one_second_response)
      partition_two_first = generate(partition_two_first_response)
      partition_two_second = generate(partition_two_second_response)

      stub_fetch([partition_one_first, partition_two_first])
      fetcher.send(:handle_seek, topic, 0, 0)
      fetcher.send(:handle_seek, topic, 1, 0)
      fetcher.send(:step)

      expect(fetcher.instance_variable_get(:@next_offsets)[topic][0]).to eql(10)
      expect(fetcher.instance_variable_get(:@next_offsets)[topic][1]).to eql(9)

      stub_fetch([partition_one_second, partition_two_second])
      fetcher.send(:step)

      expect(fetcher.instance_variable_get(:@next_offsets)[topic][0]).to eql(15)
      expect(fetcher.instance_variable_get(:@next_offsets)[topic][1]).to eql(12)

      delivered = []
      2.times do
        _tag, batches = fetcher.send(:poll)
        batches.each { |batch| delivered.concat(batch.messages.map(&:value)) }
      end

      expect(delivered).to eql(%w[p2-new-txn p1-plain p1-new-txn p2-plain])
    end
  end
end
