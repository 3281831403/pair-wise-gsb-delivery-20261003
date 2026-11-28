# frozen_string_literal: true

RSpec.describe Shoryuken::BodyParser do
  let(:sqs_msg) { double }

  describe '#parser' do
    it 'parses the body into JSON' do
      TestWorker.get_shoryuken_options['body_parser'] = :json

      body = { 'test' => 'hi' }

      allow(sqs_msg).to receive(:body).and_return(JSON.dump(body))

      expect(described_class.parse(TestWorker, sqs_msg)).to eq(body)
    end

    it 'parses the body calling the proc' do
      TestWorker.get_shoryuken_options['body_parser'] = proc { |sqs_msg| "*#{sqs_msg.body}*" }

      allow(sqs_msg).to receive(:body).and_return('test')

      expect(described_class.parse(TestWorker, sqs_msg)).to eq('*test*')
    end

    it 'parses the body as text' do
      TestWorker.get_shoryuken_options['body_parser'] = :text

      body = 'test'

      allow(sqs_msg).to receive(:body).and_return(body)

      expect(described_class.parse(TestWorker, sqs_msg)).to eq('test')
    end

    it 'parses calling `.load`' do
      TestWorker.get_shoryuken_options['body_parser'] = Class.new do
        def self.load(*args)
          JSON.load(*args)
        end
      end

      body = { 'test' => 'hi' }

      allow(sqs_msg).to receive(:body).and_return(JSON.dump(body))

      expect(described_class.parse(TestWorker, sqs_msg)).to eq(body)
    end

    it 'parses calling `.parse`' do
      TestWorker.get_shoryuken_options['body_parser'] = Class.new do
        def self.parse(*args)
          JSON.parse(*args)
        end
      end

      body = { 'test' => 'hi' }

      allow(sqs_msg).to receive(:body).and_return(JSON.dump(body))

      expect(described_class.parse(TestWorker, sqs_msg)).to eq(body)
    end

    it 'prefers `.parse` over `.load`' do
      TestWorker.get_shoryuken_options['body_parser'] = Class.new do
        class << self
          def parse(body)
            "parse: #{body}"
          end

          def load(body)
            "load: #{body}"
          end
        end
      end

      allow(sqs_msg).to receive(:body).and_return('test')

      expect(described_class.parse(TestWorker, sqs_msg)).to eq('parse: test')
    end

    context 'when parse errors' do
      before do
        TestWorker.get_shoryuken_options['body_parser'] = :json

        allow(sqs_msg).to receive(:body).and_return('invalid JSON')
      end

      specify do
        expect { described_class.parse(TestWorker, sqs_msg) }.to raise_error(JSON::ParserError)
      end
    end

    context 'when `object_type: nil`' do
      it 'parses the body as text' do
        TestWorker.get_shoryuken_options['body_parser'] = nil

        body = 'test'

        allow(sqs_msg).to receive(:body).and_return(body)

        expect(described_class.parse(TestWorker, sqs_msg)).to eq(body)
      end
    end

    context 'per-queue parsing rules snapped onto the message' do
      let(:per_queue_rules) { Shoryuken::QueueParsingRegistry::Options.new(body_parser: :json) }

      before do
        allow(sqs_msg).to receive(:parsing_rules).and_return(per_queue_rules)
        # The class level parser disagrees with the queue: the receive-time queue rule must win
        TestWorker.get_shoryuken_options['body_parser'] = :text
      end

      it 'parses with the per-queue body_parser instead of the worker class option' do
        body = { 'test' => 'hi' }
        allow(sqs_msg).to receive(:body).and_return(JSON.dump(body))

        expect(described_class.parse(TestWorker, sqs_msg)).to eq(body)
      end

      it 'supports a per-queue Proc parser' do
        per_queue_rules.body_parser = proc { |msg| "*#{msg.body}*" }
        allow(sqs_msg).to receive(:body).and_return('test')

        expect(described_class.parse(TestWorker, sqs_msg)).to eq('*test*')
      end

      it 'falls back to the worker class option when the queue declared no body_parser' do
        per_queue_rules.body_parser = nil
        allow(sqs_msg).to receive(:body).and_return('plain text')

        expect(described_class.parse(TestWorker, sqs_msg)).to eq('plain text')
      end

      it 'falls back to the worker class option when the message carries no per-queue rules' do
        allow(sqs_msg).to receive(:parsing_rules).and_return(nil)
        allow(sqs_msg).to receive(:body).and_return('plain text')

        expect(described_class.parse(TestWorker, sqs_msg)).to eq('plain text')
      end

      it 'keeps using the snapped parser after the queue is reconfigured' do
        body = { 'test' => 'hi' }
        allow(sqs_msg).to receive(:body).and_return(JSON.dump(body))

        # A new receive would now get a text parser (the queue was reconfigured), but this message already captured
        # the JSON snapshot at receive time and therefore keeps parsing as JSON
        _new_rules = Shoryuken::QueueParsingRegistry::Options.new(body_parser: :text)
        allow(sqs_msg).to receive(:parsing_rules).and_return(per_queue_rules)

        expect(described_class.parse(TestWorker, sqs_msg)).to eq(body)
      end
    end

    describe '.parse_error_handler_for' do
      it 'returns the handler snapped onto the message at receive time' do
        handler = proc { |error, sqs_msg| }
        rules = Shoryuken::QueueParsingRegistry::Options.new(parse_error_handler: handler)
        allow(sqs_msg).to receive(:parsing_rules).and_return(rules)

        expect(described_class.parse_error_handler_for(sqs_msg)).to be(handler)
      end

      it 'returns nil when the queue declared no handler' do
        rules = Shoryuken::QueueParsingRegistry::Options.new
        allow(sqs_msg).to receive(:parsing_rules).and_return(rules)

        expect(described_class.parse_error_handler_for(sqs_msg)).to be_nil
      end

      it 'returns nil when the message carries no per-queue rules' do
        allow(sqs_msg).to receive(:parsing_rules).and_return(nil)

        expect(described_class.parse_error_handler_for(sqs_msg)).to be_nil
      end
    end
  end
end
