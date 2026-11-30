# frozen_string_literal: true

require "fake_broker"
require "fake_producer_interceptor"
require "timecop"
require "kafka/partitioner"
require "kafka/interceptors"

describe Kafka::Producer do
  let(:logger) { LOGGER }
  let(:instrumenter) { Kafka::Instrumenter.new(client_id: "test") }
  let(:broker1) { FakeBroker.new }
  let(:broker2) { FakeBroker.new }
  let(:compressor) { double(:compressor) }
  let(:cluster) { double(:cluster) }
  let(:transaction_manager) { double(:transaction_manager) }
  let(:producer) { initialize_producer }
  let(:partitioner) { Kafka::Partitioner.new }

  before do
    allow(cluster).to receive(:mark_as_stale!)
    allow(cluster).to receive(:refresh_metadata_if_necessary!)
    allow(cluster).to receive(:add_target_topics)

    allow(cluster).to receive(:get_leader).with("greetings", 0) { broker1 }
    allow(cluster).to receive(:get_leader).with("greetings", 1) { broker2 }
    allow(cluster).to receive(:disconnect).and_return(nil)

    allow(compressor).to receive(:compress) {|message_set| message_set }

    allow(transaction_manager).to receive(:idempotent?).and_return(false)
    allow(transaction_manager).to receive(:transactional?).and_return(false)
    allow(transaction_manager).to receive(:next_sequence_for).and_return(0)
    allow(transaction_manager).to receive(:producer_id).and_return(-1)
    allow(transaction_manager).to receive(:producer_epoch).and_return(0)
    allow(transaction_manager).to receive(:transactional_id).and_return(nil)
    allow(transaction_manager).to receive(:send_offsets_to_txn).and_return(nil)
    allow(transaction_manager).to receive(:close).and_return(nil)
  end

  describe "#produce" do
    before do
      allow(cluster).to receive(:partitions_for).with("greetings") { [0, 1, 2, 3] }
    end

    it "writes the message to the buffer" do
      producer.produce("hello", key: "greeting1", topic: "greetings")

      expect(producer.buffer_size).to eq 1
    end

    it "allows explicitly setting the partition" do
      producer.produce("hello", key: "greeting1", topic: "greetings", partition: 1)

      expect(producer.buffer_size).to eq 1
    end

    it "allows implicitly setting the partition using a partition key" do
      producer.produce("hello", key: "greeting1", topic: "greetings", partition_key: "hey")

      expect(producer.buffer_size).to eq 1
    end

    it "raises BufferOverflow if the max buffer size is exceeded" do
      producer = initialize_producer(max_buffer_size: 2)

      producer.produce("hello1", topic: "greetings", partition: 0)
      producer.produce("hello1", topic: "greetings", partition: 0)

      expect {
        producer.produce("hello1", topic: "greetings", partition: 0)
      }.to raise_error(Kafka::BufferOverflow)

      expect(producer.buffer_size).to eq 2
    end

    it "works even when Kafka is unavailable" do
      allow(broker1).to receive(:produce).and_raise(Kafka::Error)
      allow(broker2).to receive(:produce).and_raise(Kafka::Error)

      producer.produce("hello", key: "greeting1", topic: "greetings", partition_key: "hey")

      expect(producer.buffer_size).to eq 1

      # Only when we try to send the messages to Kafka do we experience the issue.
      expect {
        producer.deliver_messages
      }.to raise_exception(Kafka::Error)
    end

    it "requires `partition` to be an Integer" do
      expect {
        producer.produce("hello", topic: "greetings", partition: "x")
      }.to raise_exception(ArgumentError)
    end

    it "converts the value to a string" do
      producer.produce(42, topic: "greetings", partition: 0)

      producer.deliver_messages

      expect(broker1.messages.map(&:value)).to eq ["42"]
    end

    it "doesn't convert the value to a string if it's nil" do
      producer.produce(nil, topic: "greetings", partition: 0)

      producer.deliver_messages

      expect(broker1.messages.map(&:value)).to eq [nil]
    end

    it "converts `key` to a string" do
      producer.produce("hello", topic: "greetings", key: 42, partition: 0)

      producer.deliver_messages

      expect(broker1.messages.map(&:key)).to eq ["42"]
    end

    it "doesn't convert `key` to a string if it's nil" do
      producer.produce("hello", topic: "greetings", key: nil, partition: 0)

      producer.deliver_messages

      expect(broker1.messages.map(&:key)).to eq [nil]
    end

    it "requires `topic` to be a String" do
      expect {
        producer.produce("hello", topic: :topic)
      }.to raise_exception(NoMethodError, /to_str/)
    end
  end

  describe "#deliver_messages" do
    let(:now) { Time.now }

    before(:each) do
      Timecop.freeze(now)
    end

    after(:each) do
      Timecop.return
    end

    it "sends messages to the leader of the partition being written to" do
      producer.produce("hello1", key: "greeting1", topic: "greetings", partition: 0)
      producer.produce("hello2", key: "greeting2", topic: "greetings", partition: 1)

      producer.deliver_messages

      expect(broker1.messages.map(&:value)).to eq ["hello1"]
      expect(broker2.messages.map(&:value)).to eq ["hello2"]
    end

    it "handles when a partition temporarily doesn't have a leader" do
      broker1.mark_partition_with_error(topic: "greetings", partition: 0, error_code: 5)

      producer.produce("hello1", topic: "greetings", partition: 0, headers: { hello: 'World' })

      expect { producer.deliver_messages }.to raise_error(Kafka::DeliveryFailed) {|exception|
        expect(exception.failed_messages).to eq [
          Kafka::PendingMessage.new(
            value: "hello1",
            key: nil,
            headers: {
              hello: 'World'
            },
            topic: "greetings",
            partition: 0,
            partition_key: nil,
            create_time: now
          )
        ]
      }

      # The producer was not able to write the message, but it's still buffered.
      expect(producer.buffer_size).to eq 1

      # Clear the error.
      broker1.mark_partition_with_error(topic: "greetings", partition: 0, error_code: 0)

      producer.deliver_messages

      expect(producer.buffer_size).to eq 0
    end

    it "handles multiple messages for a partition during retry" do
      2.times do |i|
        producer.produce("hello#{i}", topic: "greetings", key: "key")
      end

      # Raise an error when requesting partitions for the first message then
      # return successfully for subsequent calls
      partitions_for_call_count = 0
      allow(cluster).to receive(:partitions_for) do
        partitions_for_call_count += 1
        raise(Kafka::UnknownTopicOrPartition.new) if partitions_for_call_count == 1

        [0, 1]
      end

      producer.deliver_messages
      expect(broker1.messages).to be_empty
      expect(broker2.messages.map(&:value)).to eq(%w(hello0 hello1))
    end

    it "handles when there's a connection error when fetching topic metadata" do
      allow(cluster).to receive(:get_leader).and_raise(Kafka::ConnectionError)

      producer.produce("hello1", topic: "greetings", partition: 0, headers: { hello: 'World' })

      expect { producer.deliver_messages }.to raise_error(Kafka::DeliveryFailed) {|exception|
        expect(exception.failed_messages).to eq([
          Kafka::PendingMessage.new(
            value: "hello1",
            key: nil,
            headers: {
              hello: 'World'
            },
            topic: "greetings",
            partition: 0,
            partition_key: nil,
            create_time: now
          )
        ])
      }

      # The producer was not able to write the message, but it's still buffered.
      expect(producer.buffer_size).to eq 1

      # Clear the error.
      allow(cluster).to receive(:get_leader) { broker1 }

      producer.deliver_messages

      expect(producer.buffer_size).to eq 0
    end

    it "handles when there's a connection error when refreshing cluster metadata" do
      allow(cluster).to receive(:refresh_metadata_if_necessary!).and_raise(Kafka::ConnectionError)

      producer.produce("hello1", topic: "greetings", partition: 0, headers: { hello: 'World' })

      expect { producer.deliver_messages }.to raise_error(Kafka::DeliveryFailed) {|exception|
        expect(exception.failed_messages).to eq [
          Kafka::PendingMessage.new(
            value: "hello1",
            key: nil,
            headers: {
              hello: 'World'
            },
            topic: "greetings",
            partition: 0,
            partition_key: nil,
            create_time: now
          )
        ]
      }

      # The producer was not able to write the message, but it's still buffered.
      expect(producer.buffer_size).to eq 1

      # Clear the error.
      allow(cluster).to receive(:refresh_metadata_if_necessary!)

      producer.deliver_messages

      expect(producer.buffer_size).to eq 0
    end

    it "clears the buffer after sending messages if no acknowledgements are required" do
      producer = initialize_producer(
        required_acks: 0, # <-- this is the important bit.
        max_retries: 2,
      )

      producer.produce("hello1", topic: "greetings", partition: 0)
      producer.deliver_messages

      # The producer was not able to write the message, but it's still buffered.
      expect(producer.buffer_size).to eq 0
    end

    it "sends a notification when there's an error finding the leader for a partition" do
      allow(cluster).to receive(:get_leader).and_raise(Kafka::UnknownTopicOrPartition.new("hello"))

      events = []

      subscriber = proc {|*args|
        events << ActiveSupport::Notifications::Event.new(*args)
      }

      ActiveSupport::Notifications.subscribed(subscriber, "topic_error.producer.kafka") do
        producer.produce("hello1", topic: "greetings", partition: 0)
        expect { producer.deliver_messages }.to raise_error(Kafka::DeliveryFailed)
      end

      event = events.last

      expect(event.payload[:topic]).to eq "greetings"
      expect(event.payload[:exception]).to eq ["Kafka::UnknownTopicOrPartition", "hello"]
    end

    it "sends a notification when there's an error writing messages to a partition" do
      broker1.mark_partition_with_error(
        topic: "greetings",
        partition: 0,
        error_code: 3,
      )

      events = []

      subscriber = proc {|*args|
        events << ActiveSupport::Notifications::Event.new(*args)
      }

      ActiveSupport::Notifications.subscribed(subscriber, "topic_error.producer.kafka") do
        producer.produce("hello1", topic: "greetings", partition: 0)
        expect { producer.deliver_messages }.to raise_error(Kafka::DeliveryFailed)
      end

      event = events.last

      expect(event.payload[:topic]).to eq "greetings"
      expect(event.payload[:exception]).to eq ["Kafka::UnknownTopicOrPartition", "Kafka::UnknownTopicOrPartition"]
    end
  end

  describe "sticky partitioning" do
    let(:partitioner) { Kafka::Partitioner.new(sticky: true) }
    let(:broker3) { FakeBroker.new }

    before do
      allow(cluster).to receive(:partitions_for).with("topicA") { [0, 1, 2] }
      allow(cluster).to receive(:partitions_for).with("topicB") { [0, 1, 2] }

      allow(cluster).to receive(:get_leader).with("topicA", 0) { broker1 }
      allow(cluster).to receive(:get_leader).with("topicA", 1) { broker2 }
      allow(cluster).to receive(:get_leader).with("topicA", 2) { broker3 }
      allow(cluster).to receive(:get_leader).with("topicB", 0) { broker1 }
      allow(cluster).to receive(:get_leader).with("topicB", 1) { broker2 }
      allow(cluster).to receive(:get_leader).with("topicB", 2) { broker3 }
    end

    it "keeps keyless batches on the sticky partition through failure and retry, " \
       "and only re-selects after the batch has been acknowledged" do
      producer = initialize_producer(max_retries: 0)

      # topicA's first keyless batch sticks to partition 2; topicB gets its own
      # independent selection.
      allow(partitioner).to receive(:rand).and_return(2, 1)

      producer.produce("a1", topic: "topicA")
      producer.produce("b1", topic: "topicB")
      producer.produce("a2", topic: "topicA")
      producer.produce("b2", topic: "topicB")
      producer.produce("a-explicit", topic: "topicA", partition: 0)
      # crc32("yolo") % 3 == 0, so the keyed message hashes to partition 0.
      producer.produce("a-keyed", topic: "topicA", partition_key: "yolo")

      # The broker rejects writes to topicA/2 for one round.
      broker3.mark_partition_with_error(topic: "topicA", partition: 2, error_code: 3)

      expect { producer.deliver_messages }.to raise_error(Kafka::DeliveryFailed) {|exception|
        expect(exception.failed_messages.map(&:value)).to contain_exactly("a1", "a2")
        expect(exception.failed_messages.map(&:partition)).to eq [2, 2]
      }

      # Partition 0 was acknowledged in the first round: the explicit message
      # and the keyed message, which still hashes to its own partition.
      expect(broker1.messages_for(topic: "topicA", partition: 0).map(&:value)).to eq %w[a-explicit a-keyed]

      # topicB's batch was delivered on its own sticky partition.
      expect(broker2.messages_for(topic: "topicB", partition: 1).map(&:value)).to eq %w[b1 b2]

      # Nothing made it to topicA/2 yet.
      expect(broker3.messages).to be_empty

      # While the selection is still valid, new keyless messages keep joining it.
      producer.produce("a3", topic: "topicA")

      # topicA/2 recovers; the old messages bound to it are redelivered there.
      broker3.mark_partition_with_error(topic: "topicA", partition: 2, error_code: 0)

      producer.deliver_messages

      expect(broker3.messages_for(topic: "topicA", partition: 2).map(&:value)).to eq %w[a1 a2 a3]
      expect(producer.buffer_size).to eq 0

      # The batch built on the previous selection has been acknowledged, so
      # the next keyless message selects a new partition.
      allow(partitioner).to receive(:rand).and_return(1)

      producer.produce("a4", topic: "topicA")
      producer.deliver_messages

      expect(broker2.messages_for(topic: "topicA", partition: 1).map(&:value)).to eq ["a4"]

      # Keyed messages are unaffected by the rotation.
      producer.produce("a-keyed-2", topic: "topicA", partition_key: "yolo")
      producer.deliver_messages

      expect(broker1.messages_for(topic: "topicA", partition: 0).map(&:value)).to eq %w[a-explicit a-keyed a-keyed-2]
    end

    it "routes new keyless messages to an available partition when metadata drops the sticky one, " \
       "while records already bound to it keep their original assignment" do
      producer = initialize_producer(max_retries: 0)

      allow(partitioner).to receive(:rand).and_return(2)

      producer.produce("a1", topic: "topicA")

      # Bind a1 to partition 2 by failing a delivery round.
      broker3.mark_partition_with_error(topic: "topicA", partition: 2, error_code: 3)

      expect { producer.deliver_messages }.to raise_error(Kafka::DeliveryFailed) {|exception|
        expect(exception.failed_messages.map(&:partition)).to eq [2]
      }

      # Metadata now reports partition 2 as unavailable.
      allow(cluster).to receive(:partitions_for).with("topicA") { [0, 1] }
      allow(partitioner).to receive(:rand).and_return(1)

      # This message is not yet assigned, so it must go to an available partition.
      producer.produce("a2", topic: "topicA")
      # crc32("yolo") % 2 == 1, so the keyed message hashes to partition 1
      # against the updated partition count.
      producer.produce("a-keyed", topic: "topicA", partition_key: "yolo")

      broker3.mark_partition_with_error(topic: "topicA", partition: 2, error_code: 0)

      producer.deliver_messages

      # The record already bound to partition 2 kept its original assignment
      # and was delivered with the usual retry/error handling.
      expect(broker3.messages_for(topic: "topicA", partition: 2).map(&:value)).to eq ["a1"]
      # The new keyless message and the keyed message went to an available partition.
      expect(broker2.messages_for(topic: "topicA", partition: 1).map(&:value)).to eq %w[a2 a-keyed]
      expect(producer.buffer_size).to eq 0
    end

    it "does not notify custom partitioners that do not implement on_delivery" do
      custom_partitioner = double(:partitioner)
      producer = initialize_producer(partitioner: custom_partitioner)

      allow(custom_partitioner).to receive(:call).with(3, anything).and_return(0)

      producer.produce("a1", topic: "topicA")

      expect { producer.deliver_messages }.not_to raise_error
      expect(broker1.messages_for(topic: "topicA", partition: 0).map(&:value)).to eq ["a1"]
    end
  end

  describe "#clear_buffer" do
    it "clears all pending messages" do
      producer.produce("hello1", topic: "greetings", partition: 0)
      expect(producer.buffer_size).to eq 1
      producer.clear_buffer
      expect(producer.buffer_size).to eq 0
    end
  end

  describe "#send_offsets_to_transaction" do
    let(:topic) { 'some_topic' }
    let(:partition) { rand(2**31) }
    let(:last_offset) { rand(2**31) }
    let(:leader_epoch) { Time.now.to_i }
    let(:group_id) { SecureRandom.uuid }
    let(:batch) do
      double(
        topic: topic,
        partition: partition,
        last_offset: last_offset,
        leader_epoch: leader_epoch
      )
    end
    it 'sends offsets to transaction manager' do
      producer.send_offsets_to_transaction(batch: batch, group_id: group_id)
      expect(transaction_manager).to have_received(:send_offsets_to_txn).with(
        offsets: {
          topic => {
            partition => {
              leader_epoch: leader_epoch,
              offset: last_offset + 1
            }
          }
        },
        group_id: group_id
      )
    end
  end

  describe '#interceptor' do
    let(:now) { Time.now }
    let(:pending_message) {
      Kafka::PendingMessage.new(
        value: "hello1",
        key: nil,
        headers: {
          hello: 'World'
        },
        topic: "greetings",
        partition: 0,
        partition_key: nil,
        create_time: now
      )
    }

    it "creates and shuts down a producer with interceptor" do
      interceptor = FakeProducerInterceptor.new
      producer = initialize_producer(
        interceptors: [interceptor],
        cluster: cluster,
        transaction_manager: transaction_manager
      )

      producer.shutdown
    end

    it "chains call" do
      interceptor1 = FakeProducerInterceptor.new(append_s: 'hello2')
      interceptor2 = FakeProducerInterceptor.new(append_s: 'hello3')
      interceptors = Kafka::Interceptors.new(interceptors: [interceptor1, interceptor2], logger: logger)
      intercepted_message = interceptors.call(pending_message)

      expect(intercepted_message).to eq Kafka::PendingMessage.new(
        value: "hello1hello2hello3",
        key: nil,
        headers: {
          hello: 'World'
        },
        topic: "greetings",
        partition: 0,
        partition_key: nil,
        create_time: now
      )
    end

    it "does not break the call chain" do
      interceptor1 = FakeProducerInterceptor.new(append_s: 'hello2', on_call_error: true)
      interceptor2 = FakeProducerInterceptor.new(append_s: 'hello3')
      interceptors = Kafka::Interceptors.new(interceptors: [interceptor1, interceptor2], logger: logger)
      intercepted_message = interceptors.call(pending_message)

      expect(intercepted_message).to eq Kafka::PendingMessage.new(
        value: "hello1hello3",
        key: nil,
        headers: {
          hello: 'World'
        },
        topic: "greetings",
        partition: 0,
        partition_key: nil,
        create_time: now
      )
    end

    it "returns original message when all interceptors fail" do
      interceptor1 = FakeProducerInterceptor.new(append_s: 'hello2', on_call_error: true)
      interceptor2 = FakeProducerInterceptor.new(append_s: 'hello3', on_call_error: true)
      interceptors = Kafka::Interceptors.new(interceptors: [interceptor1, interceptor2], logger: logger)
      intercepted_message = interceptors.call(pending_message)

      expect(intercepted_message).to eq pending_message
    end
  end

  def initialize_producer(**options)
    default_options = {
      cluster: cluster,
      transaction_manager: transaction_manager,
      logger: logger,
      instrumenter: instrumenter,
      max_retries: 2,
      retry_backoff: 0,
      compressor: compressor,
      ack_timeout: 10,
      required_acks: 1,
      max_buffer_size: 1000,
      max_buffer_bytesize: 10_000_000,
      partitioner: partitioner,
    }

    Kafka::Producer.new(**default_options.merge(options))
  end
end
