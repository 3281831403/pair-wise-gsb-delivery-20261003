# frozen_string_literal: true

# This spec exercises the acceptance scenario for runtime polling-group rebinding:
#
# - group A has its long poll for `events` open
# - the queue is rebound to group B while A's poll is still open
# - A's late response arrives first (the message it fetched before the move)
# - then B polls the queue and its own message must be processed
#
# Every message must be attributed to the queue it actually came from, and B must not be disturbed: A's late response
# is delivered, but it does not touch B's rotation, and its receipt is returned/preserved according to the assignment
# it was issued under.

RSpec.describe 'runtime polling-group rebinding' do
  let(:registry) { Shoryuken.polling_bindings }

  def message(queue_name, id)
    double(Shoryuken::Message, message_id: id, queue_name: queue_name, 'visibility_timeout=': nil)
  end

  before do
    Shoryuken.groups.clear
    registry.clear
    Shoryuken.add_group('A', 1)
    Shoryuken.add_group('B', 1)
    Shoryuken.add_queue('events', 1, 'A')
    allow(Shoryuken::Processor).to receive(:process)
  end

  it 'delivers A-s late response under its origin queue and lets B poll undisturbed' do
    strategy_a = Shoryuken::Polling::WeightedRoundRobin.new(%w[events])
    manager_a = Shoryuken::Manager.new('A', double(fetch: []), strategy_a, 1, Concurrent::ImmediateExecutor.new)
    allow(manager_a).to receive(:running?).and_return(true)
    allow(manager_a).to receive(:sleep)

    # A captured this attribution when it issued the poll
    binding_a = registry.binding_for('events')
    polled = Shoryuken::Polling::QueueConfiguration.new('events', {}, binding_a)

    # Operator rebinds the queue to B while A's poll is open
    Shoryuken.rebind_queue('events', to: 'B')

    # A's late response arrives first
    late = message('events', 'from-A')
    allow(manager_a).to receive(:ready).and_return(1)
    manager_a.instance_variable_get(:@fetcher).define_singleton_method(:fetch) { |_q, _l| [late] }

    manager_a.send(:dispatch_single_messages, polled)

    # A processed what it already received, under the queue it actually came from
    expect(Shoryuken::Processor).to have_received(:process).with('events', late)
    # A did not feed its own (now stale) strategy, so B's rotation is untouched
    expect(strategy_a.active_queues).to eq([['events', 1]])

    # B now polls and completes its own fetch without interference
    strategy_b = Shoryuken::Polling::WeightedRoundRobin.new([])
    strategy_b.add_queue('events', 1)
    manager_b = Shoryuken::Manager.new('B', double, strategy_b, 1, Concurrent::ImmediateExecutor.new)
    allow(manager_b).to receive(:running?).and_return(true)

    own = message('events', 'from-B')
    allow(manager_b.instance_variable_get(:@fetcher)).to receive(:fetch).and_return([own])
    allow(strategy_b).to receive(:messages_found)

    current = Shoryuken::Polling::QueueConfiguration.new('events', {}, registry.binding_for('events'))
    manager_b.send(:dispatch_single_messages, current)

    expect(Shoryuken::Processor).to have_received(:process).with('events', own)
    expect(strategy_b).to have_received(:messages_found).with('events', 1)
  end

  it 'returns A-s late response to SQS when the queue is unbound instead of delivering it' do
    strategy_a = Shoryuken::Polling::WeightedRoundRobin.new(%w[events])
    manager_a = Shoryuken::Manager.new('A', double, strategy_a, 1, Concurrent::ImmediateExecutor.new)
    allow(manager_a).to receive(:running?).and_return(true)
    allow(Shoryuken.logger).to receive(:info)

    binding_a = registry.binding_for('events')
    polled = Shoryuken::Polling::QueueConfiguration.new('events', {}, binding_a)
    late = message('events', 'from-A')

    Shoryuken.rebind_queue('events', to: nil)
    allow(manager_a.instance_variable_get(:@fetcher)).to receive(:fetch).and_return([late])

    manager_a.send(:dispatch_single_messages, polled)

    expect(late).to have_received(:visibility_timeout=).with(0)
    expect(Shoryuken::Processor).not_to have_received(:process)
  end
end
