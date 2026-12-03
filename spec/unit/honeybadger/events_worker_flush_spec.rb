require "timeout"

require "honeybadger/events_worker"
require "honeybadger/config"
require "honeybadger/backend"

describe Honeybadger::EventsWorker do
  class ControlledEventsBackend
    attr_reader :sent

    def initialize
      @sent = []
      @calls = Queue.new
      @gates = Queue.new
      @mutex = Mutex.new
    end

    def notify(*)
      Honeybadger::Backend::Null::StubbedResponse.new
    end

    def event(batch)
      @mutex.synchronize { @sent << batch.dup }
      @calls << batch.dup
      @gates.pop
    end

    def next_call
      Timeout.timeout(3) { @calls.pop }
    end

    def ack
      @gates << Honeybadger::Backend::Response.new(201)
    end

    def call_count
      @mutex.synchronize { @sent.length }
    end
  end

  let(:backend) { ControlledEventsBackend.new }
  let(:config) {
    Honeybadger::Config.new(
      logger: NULL_LOGGER,
      debug: true,
      backend: backend,
      "events.batch_size": 100,
      "events.timeout": 10_000
    )
  }
  let(:instance) { described_class.new(config) }

  after { instance.shutdown(true) }

  it "wakes each flush credential independently and interrupts an abandoned batch" do
    first = {event_type: "batch.one", value: 1}
    second = {event_type: "batch.two", value: 2}

    instance.start
    instance.push(first)
    a_token = instance.flush_token(:a)
    a_thread = Thread.new { instance.flush(a_token) }

    expect(backend.next_call).to eq([first])
    expect(a_thread).to be_alive

    instance.push(second)
    b_token = instance.flush_token(:b)
    b_thread = Thread.new { instance.flush(b_token) }

    backend.ack
    a_result = a_thread.value
    expect(a_result.status).to eq(:success)
    expect(a_result.committed_frontier).to eq(1)
    expect(a_result.entries).to eq([first])
    expect(a_result.confirmed_events).to eq([first])

    expect(backend.next_call).to eq([second])
    expect(b_thread).to be_alive

    instance.shutdown(true)
    b_result = b_thread.value
    expect(b_result.status).to eq(:interrupted)
    expect(b_result.committed_frontier).to eq(1)
    expect(b_result.entries).to eq([second])
    expect(b_result.unconfirmed_events).to eq([second])

    expect(instance.flush(b_token).status).to eq(:interrupted)
    expect(backend.call_count).to eq(2)
  end

  it "keeps an unconfirmed in-flight entry in the credential's result after a cancelled wait" do
    event = {event_type: "slow", value: 3}

    instance.start
    instance.push(event)
    token = instance.flush_token(:slow)

    cancelled = instance.flush(token, timeout: 0.05)
    expect(cancelled.status).to eq(:cancelled)
    expect(cancelled.committed_frontier).to eq(0)
    expect(cancelled.unconfirmed_events).to eq([event])

    backend.ack
    result = instance.flush(token)
    expect(result.status).to eq(:success)
    expect(result.committed_frontier).to eq(1)
    expect(result.events).to eq([event])
    expect(backend.call_count).to eq(1)
  end
end
