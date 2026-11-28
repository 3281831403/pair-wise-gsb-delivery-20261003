# frozen_string_literal: true

RSpec.describe Shoryuken::QueueParsingRegistry do
  subject(:registry) { described_class.new }

  describe '#configure' do
    it 'stores the per-queue rules keyed by the stringified queue name' do
      registry.configure(:events, body_parser: :json)

      rules = registry[:events]

      expect(rules.body_parser).to eq(:json)
      expect(rules.parse_error_handler).to be_nil
    end

    it 'stores a parse error handler next to the body parser' do
      handler = proc { |error, sqs_msg| }

      registry.configure('events', body_parser: :json, parse_error_handler: handler)

      rules = registry['events']

      expect(rules.body_parser).to eq(:json)
      expect(rules.parse_error_handler).to be(handler)
    end

    it 'keeps previous keys when a later configure call omits them' do
      handler = proc { |error, sqs_msg| }
      registry.configure('events', body_parser: :json, parse_error_handler: handler)

      registry.configure('events', body_parser: :text)

      rules = registry['events']

      expect(rules.body_parser).to eq(:text)
      expect(rules.parse_error_handler).to be(handler)
    end

    it 'removes an override when the key is explicitly set to nil' do
      registry.configure('events', body_parser: :json)

      registry.configure('events', body_parser: nil)

      expect(registry['events']).to be_nil
    end

    it 'drops only the nil key while keeping the other overrides' do
      handler = proc { |error, sqs_msg| }
      registry.configure('events', body_parser: :json, parse_error_handler: handler)

      registry.configure('events', body_parser: nil)

      rules = registry['events']

      expect(rules.body_parser).to be_nil
      expect(rules.parse_error_handler).to be(handler)
    end

    it 'keeps rules of different queues independent' do
      registry.configure('queue_a', body_parser: :json)
      registry.configure('queue_b', body_parser: :text)

      expect(registry['queue_a'].body_parser).to eq(:json)
      expect(registry['queue_b'].body_parser).to eq(:text)
    end

    it 'rejects unknown option keys' do
      expect { registry.configure('events', unknown: 1) }
        .to raise_error(ArgumentError, /Unknown queue parsing option\(s\): unknown/)
    end
  end

  describe '#[]' do
    it 'returns nil for a queue without per-queue rules' do
      expect(registry['never_configured']).to be_nil
    end

    it 'returns a frozen snapshot detached from later configuration changes' do
      registry.configure('events', body_parser: :json)

      snapshot = registry['events']
      registry.configure('events', body_parser: :text)

      expect(snapshot).to be_frozen
      expect(snapshot.body_parser).to eq(:json)
      expect(registry['events'].body_parser).to eq(:text)
    end

    it 'returns a distinct object on every lookup so callers never share mutable state' do
      registry.configure('events', body_parser: :json)

      expect(registry['events']).not_to be(registry['events'])
      expect(registry['events'].body_parser).to eq(registry['events'].body_parser)
    end
  end

  describe '#clear' do
    it 'removes every per-queue rule so queues fall back to the worker class options' do
      registry.configure('events', body_parser: :json)

      registry.clear

      expect(registry['events']).to be_nil
    end
  end
end
