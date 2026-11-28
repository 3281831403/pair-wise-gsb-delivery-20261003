# frozen_string_literal: true

RSpec.describe Shoryuken::Processor do
  let(:manager)   { double Shoryuken::Manager }
  let(:sqs_queue) { double Shoryuken::Queue, visibility_timeout: 30 }
  let(:queue)     { 'default' }

  let(:sqs_msg) do
    double(
      Shoryuken::Message,
      queue_url: queue,
      body: 'test',
      message_attributes: {},
      message_id: SecureRandom.uuid,
      receipt_handle: SecureRandom.uuid,
      parsing_rules: nil
    )
  end

  before do
    allow(manager).to receive(:async).and_return(manager)
    allow(manager).to receive(:real_thread)
    allow(Shoryuken::Client).to receive(:queues).with(queue).and_return(sqs_queue)
  end

  subject { described_class.new(queue, sqs_msg) }

  describe '#process' do
    it 'sets log context' do
      expect(Shoryuken::Logging).to receive(:with_context).with("TestWorker/#{queue}/#{sqs_msg.message_id}")

      allow_any_instance_of(TestWorker).to receive(:perform)
      allow(sqs_msg).to receive(:body)

      subject.process
    end

    context 'when custom middleware' do
      let(:queue) { 'worker_called_middleware' }

      class WorkerCalledMiddleware
        def call(worker, queue, sqs_msg, _body)
          # called is defined with `allow(...).to receive(...)`
          worker.called(sqs_msg, queue)
          yield
        end
      end

      before do
        class WorkerCalledMiddlewareWorker
          include Shoryuken::Worker

          shoryuken_options queue: 'worker_called_middleware'

          def perform(sqs_msg, body); end
        end
      end

      context 'server' do
        before do
          allow_any_instance_of(Shoryuken::Options).to receive(:server?).and_return(true)
          WorkerCalledMiddlewareWorker.instance_variable_set(:@_server_chain, nil) # un-memoize middleware

          Shoryuken.configure_server do |config|
            config.server_middleware do |chain|
              chain.add WorkerCalledMiddleware
            end
          end
        end

        after do
          Shoryuken.configure_server do |config|
            config.server_middleware do |chain|
              chain.remove WorkerCalledMiddleware
            end
          end
        end

        it 'invokes middleware' do
          expect_any_instance_of(WorkerCalledMiddlewareWorker).to receive(:perform).with(sqs_msg, sqs_msg.body)
          expect_any_instance_of(WorkerCalledMiddlewareWorker).to receive(:called).with(sqs_msg, queue)

          subject.process
        end
      end

      context 'client' do
        before do
          allow_any_instance_of(Shoryuken::Options).to receive(:server?).and_return(false)
          WorkerCalledMiddlewareWorker.instance_variable_set(:@_server_chain, nil) # un-memoize middleware

          Shoryuken.configure_server do |config|
            config.server_middleware do |chain|
              chain.add WorkerCalledMiddleware
            end
          end
        end

        after do
          Shoryuken.configure_server do |config|
            config.server_middleware do |chain|
              chain.remove WorkerCalledMiddleware
            end
          end
        end

        it "doesn't invoke middleware" do
          expect_any_instance_of(WorkerCalledMiddlewareWorker).to receive(:perform).with(sqs_msg, sqs_msg.body)
          expect_any_instance_of(WorkerCalledMiddlewareWorker).to_not receive(:called).with(sqs_msg, queue)

          subject.process
        end
      end
    end

    it 'performs with delete' do
      TestWorker.get_shoryuken_options['auto_delete'] = true

      expect_any_instance_of(TestWorker).to receive(:perform).with(sqs_msg, sqs_msg.body)

      expect(sqs_queue).to receive(:delete_messages).with(entries: [{ id: '0', receipt_handle: sqs_msg.receipt_handle }])

      subject.process
    end

    context 'when the worker leaves a Fiber scheduler set' do
      let(:scheduler) do
        Class.new do
          def block(*); end
          def unblock(*); end
          def kernel_sleep(*); end
          def io_wait(*); end
          def close; end
        end.new
      end

      it 'sets back the previous scheduler and logs a warning' do
        allow_any_instance_of(TestWorker).to receive(:perform) { Fiber.set_scheduler(scheduler) }
        allow(sqs_queue).to receive(:delete_messages)

        expect(Shoryuken.logger).to receive(:warn) do |&block|
          expect(block.call).to eq(
            "A job on #{queue} left a Fiber scheduler set; Shoryuken set back the previous one after the job"
          )
        end

        subject.process

        expect(Fiber.scheduler).to be_nil
      end

      it 'sets back the previous scheduler when the worker raises' do
        allow_any_instance_of(TestWorker).to receive(:perform) do
          Fiber.set_scheduler(scheduler)
          raise 'failed'
        end
        allow(Shoryuken.logger).to receive(:warn)

        expect { subject.process }.to raise_error('failed')
        expect(Fiber.scheduler).to be_nil
      end
    end

    it 'does not warn when the worker leaves no Fiber scheduler set' do
      allow_any_instance_of(TestWorker).to receive(:perform)
      allow(sqs_queue).to receive(:delete_messages)

      expect(Shoryuken.logger).not_to receive(:warn)

      subject.process
    end

    it 'performs without delete' do
      TestWorker.get_shoryuken_options['auto_delete'] = false

      expect_any_instance_of(TestWorker).to receive(:perform).with(sqs_msg, sqs_msg.body)

      expect(sqs_queue).to_not receive(:delete_messages)

      subject.process
    end

    context 'when shoryuken_class header' do
      let(:sqs_msg) do
        double(
          Shoryuken::Message,
          queue_url: queue,
          body: 'test',
          message_attributes: {
            'shoryuken_class' => {
              string_value: TestWorker.to_s,
              data_type: 'String'
            }
          },
          message_id: SecureRandom.uuid,
          receipt_handle: SecureRandom.uuid
        )
      end

      it 'performs without delete' do
        Shoryuken.worker_registry.clear # unregister TestWorker

        expect_any_instance_of(TestWorker).to receive(:perform).with(sqs_msg, sqs_msg.body)

        expect(sqs_queue).to_not receive(:delete_messages)

        subject.process
      end
    end

    context 'when the body parser returns a value' do
      [nil, false, 'parsed'].each do |parsed|
        it "parses the body once when it is #{parsed.inspect}" do
          calls = 0
          TestWorker.get_shoryuken_options['body_parser'] = proc do
            calls += 1
            parsed
          end

          expect_any_instance_of(TestWorker).to receive(:perform).with(sqs_msg, parsed)

          subject.process

          expect(calls).to eq(1)
        end
      end
    end

    context 'when specifying a reloader' do
      before do
        Shoryuken.reloader = proc do |_|
          TestWorker.new.called
        end
      end

      after do
        Shoryuken.reloader = proc { |&block| block.call }
      end

      context 'when reloader is enabled' do
        before do
          Shoryuken.enable_reloading = true
        end

        it 'wraps execution in reloader' do
          expect_any_instance_of(TestWorker).to receive(:called)
          expect_any_instance_of(TestWorker).to_not receive(:perform)

          subject.process
        end

        after do
          Shoryuken.enable_reloading = false
        end
      end

      context 'when reloader is disabled' do
        it 'does not wrap execution in reloader' do
          expect_any_instance_of(TestWorker).to_not receive(:called)
          expect_any_instance_of(TestWorker).to receive(:perform).with(sqs_msg, sqs_msg.body)

          subject.process
        end
      end
    end

    context 'per-queue parsing rules' do
      let(:queue_a) { 'queue_a' }
      let(:queue_b) { 'queue_b' }

      let(:receipts) { { old_a: 'receipt-old-a', new_a: 'receipt-new-a', new_b: 'receipt-new-b' } }

      def msg(queue_name, body, receipt, rules)
        double(
          Shoryuken::Message,
          queue_url: queue_name,
          body: body,
          message_attributes: {},
          message_id: SecureRandom.uuid,
          receipt_handle: receipt,
          parsing_rules: rules
        )
      end

      before do
        # One worker class serving both queues; its class level parser is the fallback
        TestWorker.get_shoryuken_options['body_parser'] = :json
        Shoryuken.register_worker(queue_a, TestWorker)
        Shoryuken.register_worker(queue_b, TestWorker)
        allow(Shoryuken::Client).to receive(:queues).and_return(sqs_queue)
      end

      it 'parses each message with the rules snapped on it at receive time, ignoring a later config switch' do
        performed = []
        allow_any_instance_of(TestWorker).to receive(:perform) do |_worker, message, body|
          performed << [message.receipt_handle, body]
        end

        # A's old message was received while A still parsed JSON, and carries the JSON snapshot
        json_body = { 'event' => 'old' }
        old_a = msg(queue_a, JSON.dump(json_body), receipts[:old_a],
                    Shoryuken::QueueParsingRegistry::Options.new(body_parser: :json))

        # Then A is switched to text. A's new message carries the text snapshot; B stays JSON.
        text_body = 'plain-text-payload'
        new_a = msg(queue_a, text_body, receipts[:new_a],
                    Shoryuken::QueueParsingRegistry::Options.new(body_parser: :text))

        b_body = { 'event' => 'new-b' }
        new_b = msg(queue_b, JSON.dump(b_body), receipts[:new_b],
                    Shoryuken::QueueParsingRegistry::Options.new(body_parser: :json))

        described_class.new(queue_a, old_a).process
        described_class.new(queue_a, new_a).process
        described_class.new(queue_b, new_b).process

        by_receipt = performed.to_h

        # A's old message still parses as JSON even though A is now a text queue
        expect(by_receipt[receipts[:old_a]]).to eq(json_body)
        # A's new message follows the text rule in effect when it was received
        expect(by_receipt[receipts[:new_a]]).to eq(text_body)
        # B's rules never changed
        expect(by_receipt[receipts[:new_b]]).to eq(b_body)
      end

      it 'falls back to the worker class body_parser when the queue declared no per-queue parser' do
        allow_any_instance_of(TestWorker).to receive(:perform)
        body = { 'event' => 'fallback' }
        message = msg(queue_b, JSON.dump(body), receipts[:new_b], nil)

        expect_any_instance_of(TestWorker).to receive(:perform).with(message, body)

        described_class.new(queue_b, message).process
      end

      context 'parse failure handling' do
        it 'routes a parse failure to the source queue handler and never calls the worker' do
          handler_calls = []
          rules = Shoryuken::QueueParsingRegistry::Options.new(
            body_parser: :json,
            parse_error_handler: proc { |error, sqs_msg| handler_calls << [sqs_msg.receipt_handle, error] }
          )
          message = msg(queue_a, 'not json', receipts[:new_a], rules)

          expect_any_instance_of(TestWorker).to_not receive(:perform)

          described_class.new(queue_a, message).process

          expect(handler_calls.size).to eq(1)
          failed_receipt, error = handler_calls.first
          expect(failed_receipt).to eq(receipts[:new_a])
          expect(error).to be_a(JSON::ParserError)
        end

        it 'keeps a failure of one queue separate from a success of another queue sharing the worker class' do
          # B's message parses fine and reaches the worker; A's message fails to parse and goes to A's handler only
          performed = []
          allow_any_instance_of(TestWorker).to receive(:perform) do |_worker, message, body|
            performed << [message.receipt_handle, body]
          end

          a_handler = []
          a_rules = Shoryuken::QueueParsingRegistry::Options.new(
            body_parser: :json,
            parse_error_handler: proc { |error, sqs_msg| a_handler << [sqs_msg.receipt_handle, error] }
          )
          failing_a = msg(queue_a, 'broken json', receipts[:new_a], a_rules)

          b_body = { 'ok' => true }
          succeeding_b = msg(queue_b, JSON.dump(b_body), receipts[:new_b],
                             Shoryuken::QueueParsingRegistry::Options.new(body_parser: :json))

          described_class.new(queue_b, succeeding_b).process
          described_class.new(queue_a, failing_a).process

          # B's success is recorded with B's receipt and is not hidden by A's failure
          expect(performed.map(&:first)).to eq([receipts[:new_b]])
          expect(performed.to_h[receipts[:new_b]]).to eq(b_body)

          # A's failure is attributed to A's receipt and never reaches the worker
          expect(a_handler.map(&:first)).to eq([receipts[:new_a]])
          expect(a_handler.first.last).to be_a(JSON::ParserError)
        end

        it 'uses the handler from the receive-time snapshot when the queue is reconfigured before processing' do
          old_handler = []
          snapped = Shoryuken::QueueParsingRegistry::Options.new(
            body_parser: :json,
            parse_error_handler: proc { |error, sqs_msg| old_handler << [sqs_msg.receipt_handle, error] }
          )
          # Message received under the old rules and still holding them, although the registry changed meanwhile
          message = msg(queue_a, 'broken', receipts[:old_a], snapped)

          # A current reconfiguration would otherwise route failures elsewhere; the snapshot wins
          Shoryuken.queue_parsing_options(queue_a, body_parser: :text,
                                                     parse_error_handler: proc { |_error, _msg| raise 'must not run' })

          expect_any_instance_of(TestWorker).to_not receive(:perform)

          described_class.new(queue_a, message).process

          expect(old_handler.map(&:first)).to eq([receipts[:old_a]])
        end

        it 're-raises the parse error through the normal exception path when no per-queue handler is set' do
          message = msg(queue_b, 'broken json', receipts[:new_b], nil)

          expect { described_class.new(queue_b, message).process }.to raise_error(JSON::ParserError)
        end

        it 'parses every message of a batch with its own snapshot and routes a batch failure to the source handler' do
          TestWorker.get_shoryuken_options['batch'] = true

          rules = Shoryuken::QueueParsingRegistry::Options.new(body_parser: :json)
          first = msg(queue_a, JSON.dump('n' => 1), 'receipt-batch-1', rules)
          second = msg(queue_a, JSON.dump('n' => 2), 'receipt-batch-2', rules)
          batch = [first, second]
          def batch.message_id
            "batch-with-#{size}-messages"
          end

          performed = []
          allow_any_instance_of(TestWorker).to receive(:perform) do |_worker, sqs_msgs, bodies|
            performed << [sqs_msgs.map(&:receipt_handle), bodies]
          end

          described_class.new(queue_a, batch).process

          expect(performed.first).to eq([
            ['receipt-batch-1', 'receipt-batch-2'],
            [{ 'n' => 1 }, { 'n' => 2 }]
          ])

          # A failing parse in any message of the batch aborts the batch and reaches the source queue's handler
          handler_calls = []
          failing_rules = Shoryuken::QueueParsingRegistry::Options.new(
            body_parser: :json,
            parse_error_handler: proc { |error, sqs_msg| handler_calls << [sqs_msg.receipt_handle, error] }
          )
          failing_batch = [
            msg(queue_a, 'broken', 'receipt-batch-3', failing_rules),
            msg(queue_a, JSON.dump('n' => 4), 'receipt-batch-4', failing_rules)
          ]
          def failing_batch.message_id
            "batch-with-#{size}-messages"
          end

          expect_any_instance_of(TestWorker).to_not receive(:perform)

          described_class.new(queue_a, failing_batch).process

          expect(handler_calls.map(&:first)).to eq(['receipt-batch-3'])
          expect(handler_calls.first.last).to be_a(JSON::ParserError)
        end
      end
    end
  end
end
