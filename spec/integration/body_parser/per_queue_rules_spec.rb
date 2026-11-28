# frozen_string_literal: true

# One worker class serves two queues, A and B, and each queue declares its own body parsing rules independently of the
# class-level body_parser.
#
# Scenario:
# - A starts as a JSON queue. An old JSON message is received and stays in flight (not yet parsed).
# - A is then switched to text parsing. B stays JSON.
# - A and B each receive a new message afterwards.
# - The three messages are then processed and one of them fails to parse.
#
# Expected:
# - A's old message is still parsed with the JSON rules snapped at its receive time
# - A's new message is parsed as text with the rules in effect when it was received
# - B's message keeps the JSON rules it always had
# - A parse failure is handled by the source queue's handler and is never hidden by another queue's success

require 'timeout'

setup_sqs

DT.clear

queue_a, queue_b = DT.uuids(2)
create_test_queue(queue_a)
create_test_queue(queue_b)

Shoryuken.add_group('default', 1)
Shoryuken.add_queue(queue_a, 1, 'default')
Shoryuken.add_queue(queue_b, 1, 'default')

# A long visibility timeout keeps the fetched old message in flight while A is reconfigured
Shoryuken.sqs_client_receive_message_opts[queue_a] = { visibility_timeout: 60 }

shared_worker = Class.new do
  include Shoryuken::Worker

  # Class-level fallback; the per-queue rules below override it per queue
  shoryuken_options body_parser: :text, auto_delete: true

  def perform(sqs_msg, body)
    DT[:performed] << [sqs_msg.receipt_handle, sqs_msg.queue_name, body]
  end
end
shared_worker.get_shoryuken_options['queue'] = [queue_a, queue_b]
Shoryuken.register_worker(queue_a, shared_worker)
Shoryuken.register_worker(queue_b, shared_worker)

# A starts on JSON, B stays JSON for the whole test. A gets a dedicated parse failure handler.
Shoryuken.queue_parsing_options(queue_a, body_parser: :json,
                                           parse_error_handler: proc { |error, sqs_msg|
                                             DT[:parse_failures] << [sqs_msg.receipt_handle, sqs_msg.queue_name, error.class]
                                           })
Shoryuken.queue_parsing_options(queue_b, body_parser: :json)

shoryuken_a = Shoryuken::Client.queues(queue_a)
shoryuken_b = Shoryuken::Client.queues(queue_b)

# 1. A's old JSON message is sent and received (fetched) while A still parses JSON
old_json = { 'generation' => 'old', 'kind' => 'json' }.to_json
shoryuken_a.send_message(old_json)

def fetch_one(fetcher, queue_config)
  msgs = []
  Timeout.timeout(15) do
    sleep 0.2 while (msgs = fetcher.fetch(queue_config, 1)).empty?
  end
  msgs.first
end

fetcher = Shoryuken::Fetcher.new('default')
queue_config_a = Shoryuken::Polling::QueueConfiguration.new(queue_a, {})
old_message = fetch_one(fetcher, queue_config_a)
old_receipt = old_message.receipt_handle

# The message captured the JSON rules at receive time
assert_equal(:json, old_message.parsing_rules.body_parser)

# 2. Before the old message is parsed, switch A from JSON to text. B is untouched.
Shoryuken.queue_parsing_options(queue_a, body_parser: :text)

# 3. A and B each receive a new message under the current rules
new_text = 'plain-text-generation'
shoryuken_a.send_message(new_text)
new_b_json = { 'generation' => 'new', 'queue' => 'b' }.to_json
shoryuken_b.send_message(new_b_json)

# A new message carries the text snapshot; B's carries JSON
new_a_message = fetch_one(fetcher, queue_config_a)
new_a_receipt = new_a_message.receipt_handle
assert_equal(:text, new_a_message.parsing_rules.body_parser)

queue_config_b = Shoryuken::Polling::QueueConfiguration.new(queue_b, {})
new_b_message = fetch_one(fetcher, queue_config_b)
new_b_receipt = new_b_message.receipt_handle
assert_equal(:json, new_b_message.parsing_rules.body_parser)

# 4. Process the three messages in order through the Processor
Shoryuken::Processor.process(queue_a, old_message)
Shoryuken::Processor.process(queue_a, new_a_message)
Shoryuken::Processor.process(queue_b, new_b_message)

performed_by_receipt = DT[:performed].to_h { |receipt, _queue, body| [receipt, body] }

# A's old message still parses as JSON even though A is now a text queue
assert_equal(JSON.parse(old_json), performed_by_receipt[old_receipt])
# A's new message follows the text rule in effect when it was received
assert_equal(new_text, performed_by_receipt[new_a_receipt])
# B's rules never changed
assert_equal(JSON.parse(new_b_json), performed_by_receipt[new_b_receipt])

# 5. A's parser is replaced by one that raises. Reconfiguring only body_parser keeps A's parse_error_handler (omitted
# keys are preserved). The failing message is then attributed to its actual source queue and handled there, without
# reaching the worker or being masked by B's earlier success.
failing_handler_calls = DT[:parse_failures]
Shoryuken.queue_parsing_options(
  queue_a,
  body_parser: proc { |msg| raise ArgumentError, "cannot parse #{msg.message_id}" }
)
shoryuken_a.send_message('whatever')
failing_message = fetch_one(fetcher, queue_config_a)
failing_receipt = failing_message.receipt_handle

performed_before = DT[:performed].size
Shoryuken::Processor.process(queue_a, failing_message)

# The worker never ran for the failed message...
assert_equal(performed_before, DT[:performed].size)
# ...while B's earlier success is still recorded and was never hidden
assert(performed_by_receipt.key?(new_b_receipt))
# ...and A's own handler (snapped at receive time) owns the failure, keyed by A's receipt
failure = failing_handler_calls.find { |receipt, _queue, _error| receipt == failing_receipt }
assert(failure, 'expected the parse failure to be attributed to the A queue receipt')
assert_equal(queue_a, failure[1])
assert_equal(ArgumentError, failure[2])

delete_test_queue(queue_a)
delete_test_queue(queue_b)
