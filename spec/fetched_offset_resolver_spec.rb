# frozen_string_literal: true

describe Kafka::FetchedOffsetResolver do
  let(:broker) { double(:broker) }
  let(:logger) { LOGGER }
  let(:resolver) { described_class.new(logger: logger) }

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

  let(:topics) do
    {
      'hello' => {
        0 => {
          fetch_offset: -1,
          max_bytes: 10_000
        },
        1 => {
          fetch_offset: -2,
          max_bytes: 10_000
        },
        2 => {
          fetch_offset: 33,
          max_bytes: 10_000
        }
      },
      'hi' => {
        2 => {
          fetch_offset: 44,
          max_bytes: 10_000
        },
        3 => {
          fetch_offset: -1,
          max_bytes: 10_000
        }
      },
      'bye' => {
        0 => {
          fetch_offset: 66,
          max_bytes: 10_000
        },
        1 => {
          fetch_offset: 77,
          max_bytes: 10_000
        }
      }
    }
  end

  before do
    allow(broker).to receive(:list_offsets).and_return(
      list_offsets_response(
        'hello' => { 0 => 11, 1 => 22 },
        'hi' => { 3 => 55 }
      )
    )
  end

  it 'calls broker to update list of partition offsets' do
    expect(broker).to receive(:list_offsets).with(
      topics: {
        'hello' => [
          {
            partition: 0,
            time: -1
          },
          {
            partition: 1,
            time: -2
          }
        ],
        'hi' => [
          {
            partition: 3,
            time: -1
          }
        ]
      }
    )
    resolver.resolve!(broker, topics)
    expect(topics).to eql(
      'hello' => {
        0 => {
          fetch_offset: 11,
          max_bytes: 10_000
        },
        1 => {
          fetch_offset: 22,
          max_bytes: 10_000
        },
        2 => {
          fetch_offset: 33,
          max_bytes: 10_000
        }
      },
      'hi' => {
        2 => {
          fetch_offset: 44,
          max_bytes: 10_000
        },
        3 => {
          fetch_offset: 55,
          max_bytes: 10_000
        }
      },
      'bye' => {
        0 => {
          fetch_offset: 66,
          max_bytes: 10_000
        },
        1 => {
          fetch_offset: 77,
          max_bytes: 10_000
        }
      }
    )
  end

  context 'when the broker only answers for some of the partitions' do
    let(:topics) do
      {
        'hello' => {
          0 => {
            fetch_offset: 12,
            max_bytes: 10_000
          },
          1 => {
            fetch_offset: -2, # :earliest, needs resolving
            max_bytes: 10_000
          },
          2 => {
            fetch_offset: -1, # :latest, needs resolving
            max_bytes: 10_000
          }
        }
      }
    end

    before do
      allow(broker).to receive(:list_offsets).and_return(
        # The broker returns a genuine offset of 0 for partition 1, but leaves
        # partition 2 out of the response entirely.
        list_offsets_response('hello' => { 1 => 0 })
      )
    end

    it 'keeps the unanswered partition pending instead of treating it as offset 0' do
      resolver.resolve!(broker, topics)

      expect(topics).to eql(
        'hello' => {
          0 => { fetch_offset: 12, max_bytes: 10_000 }, # untouched
          1 => { fetch_offset: 0, max_bytes: 10_000 },  # a real zero
          2 => { fetch_offset: -1, max_bytes: 10_000 }, # still pending
        }
      )
    end

    it 'only asks for the still-pending partition on the next round' do
      resolver.resolve!(broker, topics)

      expect(broker).to receive(:list_offsets).with(
        topics: {
          'hello' => [
            {
              partition: 2,
              time: -1
            }
          ]
        }
      ).and_return(list_offsets_response('hello' => { 2 => 77 }))

      resolver.resolve!(broker, topics)

      expect(topics).to eql(
        'hello' => {
          0 => { fetch_offset: 12, max_bytes: 10_000 },
          1 => { fetch_offset: 0, max_bytes: 10_000 },
          2 => { fetch_offset: 77, max_bytes: 10_000 },
        }
      )
    end

    it 'leaves partitions that were already resolved untouched' do
      allow(broker).to receive(:list_offsets).and_return(
        list_offsets_response('hello' => { 0 => 99, 1 => 98, 2 => 97 })
      )

      expect(broker).to receive(:list_offsets).once

      resolver.resolve!(broker, topics)

      # Partition 0 was already at a non-negative offset, so it is neither
      # requested again nor overwritten by the response.
      expect(topics['hello'][0][:fetch_offset]).to eq(12)
      expect(topics['hello'][1][:fetch_offset]).to eq(98)
      expect(topics['hello'][2][:fetch_offset]).to eq(97)
    end

    it 'logs a warning naming the partitions that are still pending' do
      expect(logger).to receive(:warn).with(/hello\/2/)

      resolver.resolve!(broker, topics)
    end

    it 'does not warn when every requested partition was answered' do
      allow(broker).to receive(:list_offsets).and_return(
        list_offsets_response('hello' => { 1 => 0, 2 => 5 })
      )

      expect(logger).not_to receive(:warn)

      resolver.resolve!(broker, topics)
    end
  end
end
