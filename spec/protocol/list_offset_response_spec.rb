# frozen_string_literal: true

describe Kafka::Protocol::ListOffsetResponse do
  def topic(name, partitions)
    Kafka::Protocol::ListOffsetResponse::TopicOffsetInfo.new(
      name: name,
      partition_offsets: partitions.map {|partition, offset|
        Kafka::Protocol::ListOffsetResponse::PartitionOffsetInfo.new(
          partition: partition,
          error_code: 0,
          timestamp: 0,
          offset: offset
        )
      }
    )
  end

  describe "#offset_info_for" do
    let(:response) do
      described_class.new(topics: [topic("greetings", 0 => 0, 1 => 42)])
    end

    it "returns the info for a genuine offset of zero" do
      info = response.offset_info_for("greetings", 0)

      expect(info).not_to be_nil
      expect(info.offset).to eq(0)
      expect(info.error_code).to eq(0)
    end

    it "returns nil when the broker left the partition out of the response" do
      expect(response.offset_info_for("greetings", 2)).to be_nil
    end

    it "distinguishes a missing partition from an offset of zero" do
      expect(response.offset_info_for("greetings", 0)).not_to be_nil
      expect(response.offset_info_for("greetings", 2)).to be_nil
    end

    it "raises when the topic is entirely absent from the response" do
      expect {
        response.offset_info_for("unknown", 0)
      }.to raise_error(Kafka::UnknownTopicOrPartition, /Unknown topic unknown/)
    end

    it "propagates partition errors" do
      failing = described_class.new(
        topics: [
          Kafka::Protocol::ListOffsetResponse::TopicOffsetInfo.new(
            name: "greetings",
            partition_offsets: [
              Kafka::Protocol::ListOffsetResponse::PartitionOffsetInfo.new(
                partition: 0,
                error_code: 6, # NotLeaderForPartition
                timestamp: 0,
                offset: 0
              )
            ]
          )
        ]
      )

      expect {
        failing.offset_info_for("greetings", 0)
      }.to raise_error(Kafka::NotLeaderForPartition)
    end
  end

  describe "#offset_for" do
    let(:response) do
      described_class.new(topics: [topic("greetings", 0 => 0)])
    end

    it "returns a genuine offset of zero" do
      expect(response.offset_for("greetings", 0)).to eq(0)
    end

    it "raises when the partition is missing" do
      expect {
        response.offset_for("greetings", 1)
      }.to raise_error(Kafka::UnknownTopicOrPartition, /Unknown partition greetings\/1/)
    end

    it "raises when the topic is missing" do
      expect {
        response.offset_for("goodbyes", 0)
      }.to raise_error(Kafka::UnknownTopicOrPartition, /Unknown topic goodbyes/)
    end
  end
end
