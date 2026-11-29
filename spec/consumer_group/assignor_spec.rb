# frozen_string_literal: true

describe Kafka::ConsumerGroup::Assignor do
  let(:cluster) { double(:cluster) }
  let(:assignor) { described_class.new(cluster: cluster, strategy: strategy) }

  describe "#protocol_name" do
    subject(:protocol_name) { assignor.protocol_name }

    context "when the strategy has the method" do
      let(:strategy) { double(protocol_name: "custom") }

      it "returns the return value" do
        expect(protocol_name).to eq "custom"
      end
    end

    context "when the strategy has the method" do
      let(:strategy) { Class.new.new }

      it "returns the return value" do
        expect(protocol_name).to match /\A#<Class:0x[0-9a-f]+>\z/
      end
    end
  end

  describe "#user_data" do
    subject(:user_data) { assignor.user_data }

    context "when the strategy has the method" do
      let(:strategy) { double(user_data: "user_data") }

      it "returns the return value" do
        expect(user_data).to eq "user_data"
      end
    end

    context "when the strategy has the method" do
      let(:strategy) { Class.new.new }

      it "returns the return value" do
        expect(user_data).to be_nil
      end
    end
  end

  describe "#assign" do
    let(:strategy) do
      klass = Class.new do
        def call(cluster:, members:, partitions:)
          assignment = {}
          partition_count_per_member = (partitions.count.to_f / members.count).ceil
          partitions.each_slice(partition_count_per_member).with_index do |chunk, index|
            assignment[members.keys[index]] = chunk
          end

          assignment
        end
      end
      klass.new
    end

    it "assigns all partitions" do
      members = Hash[(0...10).map {|i| ["member#{i}", nil] }]
      topics = ["greetings"]
      partitions = (0...30).map {|i| double(:"partition#{i}", partition_id: i) }

      allow(cluster).to receive(:partitions_for) { partitions }

      assignments = assignor.assign(members: members, topics: topics)

      partitions.each do |partition|
        member = assignments.values.find {|assignment|
          assignment.topics.find {|topic, partitions|
            partitions.include?(partition.partition_id)
          }
        }

        expect(member).to_not be_nil
      end
    end

    context "when the strategy accepts a previous assignment" do
      let(:strategy) do
        strategy = Class.new do
          attr_reader :previous_assignment

          def call(cluster:, members:, partitions:, previous_assignment: nil)
            @previous_assignment = previous_assignment
            members.keys.each_with_object({}) {|member_id, assignment| assignment[member_id] = [] }
          end
        end

        strategy.new
      end

      it "forwards the previous assignment to the strategy" do
        members = { "member1" => nil }
        partitions = [double(:partition, partition_id: 0)]
        previous_assignment = { "member1" => [{ topic: "greetings", partition_id: 0 }] }

        allow(cluster).to receive(:partitions_for) { partitions }

        assignor.assign(
          members: members,
          topics: ["greetings"],
          previous_assignment: previous_assignment,
        )

        expect(strategy.previous_assignment).to eq(previous_assignment)
      end
    end

    context "when the strategy does not accept a previous assignment" do
      it "still assigns partitions without passing the extra argument" do
        members = { "member1" => nil }
        partitions = (0...2).map {|i| double(:"partition#{i}", partition_id: i) }

        allow(cluster).to receive(:partitions_for) { partitions }

        assignments = assignor.assign(
          members: members,
          topics: ["greetings"],
          previous_assignment: { "member1" => [] },
        )

        expect(assignments["member1"].topics).to eq("greetings" => [0, 1])
      end
    end
  end
end
