# frozen_string_literal: true

describe Kafka::FetchOperation do
  let(:cluster) { double(:cluster) }
  let(:broker) { double(:broker) }
  let(:logger) { Logger.new(StringIO.new) }

  let(:operation) do
    described_class.new(
      cluster: cluster,
      logger: logger,
      min_bytes: 1,
      max_bytes: 10_000,
      max_wait_time: 0,
    )
  end

  def list_offsets_response(offsets_by_topic)
    Kafka::Protocol::ListOffsetResponse.new(
      topics: offsets_by_topic.map {|topic, offsets|
        Kafka::Protocol::ListOffsetResponse::TopicOffsetInfo.new(
          name: topic,
          partition_offsets: offsets.map {|partition, offset|
            Kafka::Protocol::ListOffsetResponse::PartitionOffsetInfo.new(
              partition: partition,
              error_code: 0,
              timestamp: 0,
              offset: offset
            )
          }
        )
      }
    )
  end

  def fetch_response(topics)
    Kafka::Protocol::FetchResponse.new(
      topics: topics.map {|topic, partitions|
        Kafka::Protocol::FetchResponse::FetchedTopic.new(
          name: topic,
          partitions: partitions.map {|partition|
            Kafka::Protocol::FetchResponse::FetchedPartition.new(
              partition: partition,
              error_code: 0,
              highwater_mark_offset: 100,
              last_stable_offset: 100,
              aborted_transactions: [],
              messages: []
            )
          }
        )
      }
    )
  end

  before do
    allow(cluster).to receive(:add_target_topics)
    allow(cluster).to receive(:refresh_metadata_if_necessary!)
    allow(cluster).to receive(:mark_as_stale!)
    allow(cluster).to receive(:get_leader).and_return(broker)
  end

  context "when the broker leaves some partitions out of the list_offsets response" do
    before do
      operation.fetch_from_partition("hello", 0, offset: 12)
      operation.fetch_from_partition("hello", 1, offset: :earliest)
      operation.fetch_from_partition("hello", 2, offset: :latest)

      allow(broker).to receive(:list_offsets).and_return(
        list_offsets_response("hello" => { 1 => 0 })
      )
    end

    it "only fetches from partitions whose offset was resolved" do
      expect(broker).to receive(:fetch_messages) do |topics:, **|
        expect(topics.keys).to eq(["hello"])
        expect(topics["hello"].keys.sort).to eq([0, 1])
        expect(topics["hello"].values.map {|options| options.fetch(:fetch_offset) }.sort).to eq([0, 12])

        fetch_response("hello" => [0, 1])
      end

      operation.execute
    end

    it "never sends a negative fetch offset to the broker" do
      allow(broker).to receive(:fetch_messages) do |topics:, **|
        offsets = topics["hello"].values.map {|options| options.fetch(:fetch_offset) }
        expect(offsets).to all(be >= 0)

        fetch_response("hello" => topics["hello"].keys)
      end

      operation.execute
    end
  end

  context "when no partition offset could be resolved" do
    before do
      operation.fetch_from_partition("hello", 0, offset: :latest)

      allow(broker).to receive(:list_offsets).and_return(
        list_offsets_response("hello" => {})
      )
    end

    it "skips the fetch entirely instead of fetching from a bogus offset" do
      expect(broker).not_to receive(:fetch_messages)

      expect(operation.execute).to eq([])
    end
  end
end
