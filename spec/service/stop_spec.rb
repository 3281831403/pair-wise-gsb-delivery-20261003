# frozen_string_literal: true

# These specs drive NATS::Service#stop, the real service stop entry, to
# verify that a stop finishes every monitoring subscription it can, reports
# each unfinished drain to the caller, retries only what is left, and
# coordinates a concurrent stop.
RSpec.describe NATS::Service, "#stop" do
  before(:all) do
    @server = NatsServerControl.new
    @server.start_server(true)
  end

  after(:all) do
    @server.kill_server
  end

  let(:client) { NATS.connect }
  let(:service) { client.services.add(name: "foo", version: "1.0.0") }
  let(:other_service) { client.services.add(name: "bar", version: "1.0.0") }

  after do
    client.close unless client.closed?
  end

  # The monitoring subscriptions, in the order Monitoring builds them.
  def monitors(of = service)
    of.monitoring.instance_variable_get(:@monitors)
  end

  # Three monitors standing in for the A, B and C of the scenario, one per
  # verb, so each can be driven on its own while the remaining six keep
  # draining through the real client.
  def three_monitors(of = service)
    all = monitors(of)
    [
      all.find { |sub| sub.subject == "$SRV.PING" },
      all.find { |sub| sub.subject == "$SRV.INFO" },
      all.find { |sub| sub.subject == "$SRV.STATS" }
    ]
  end

  # Replaces client.drain_sub with a recorder whose behavior map is read on
  # every call, so a test can flip a monitor from :fail to :ok between
  # rounds. `calls` accumulates the order and count of every intercepted
  # drain, and the thread parked inside a blocked one.
  def intercept_drains(client, behavior, errors: {}, gates: {}, calls: {})
    calls[:mutex] ||= Mutex.new
    calls[:order] ||= []
    calls[:counts] ||= Hash.new(0)
    calls[:entered] ||= {}
    original = client.method(:drain_sub)

    allow(client).to receive(:drain_sub) do |sub|
      if behavior.key?(sub)
        calls[:mutex].synchronize do
          calls[:order] << sub
          calls[:counts][sub] += 1
          calls[:entered][sub] = Thread.current if behavior[sub] == :block
        end

        case behavior[sub]
        when :fail then raise errors.fetch(sub)
        when :block then gates.fetch(sub).pop
        else original.call(sub)
        end
      else
        original.call(sub)
      end
    end

    calls
  end

  def snapshot(calls, key)
    calls[:mutex].synchronize { calls[key] }
  end

  context "when every monitor drains" do
    it "returns no unfinished drain" do
      expect(service.stop).to eq({})
      expect(service.monitoring.stopped?).to be(true)
    end

    it "runs the stop callback once, without an error" do
      stop_events = []
      service.on_stop { |error| stop_events << error }

      service.stop

      expect(stop_events).to eq([nil])
    end

    it "passes the caller error to the stop callback" do
      error = RuntimeError.new("boom")
      seen = nil
      service.on_stop { |stop_error| seen = stop_error }

      expect(service.stop(error)).to eq({})
      expect(seen).to equal(error)
    end
  end

  context "when a monitor fails while another is still finishing" do
    it "finishes the round, reports A, retries only A and shares the concurrent result" do
      a, b, c = three_monitors
      io_error = IOError.new("A drain failed")
      c_gate = Queue.new
      behavior = {a => :fail, b => :ok, c => :block}
      calls = intercept_drains(
        client,
        behavior,
        errors: {a => io_error},
        gates: {c => c_gate}
      )

      stop_events = []
      service.on_stop { |error| stop_events << error }

      first_result = nil
      second_result = nil
      first = Thread.new { first_result = service.stop }

      # The first stop is now paused inside C's drain.
      wait_until(description: "the first stop is draining C") do
        snapshot(calls, :entered)[c] == first
      end

      second = Thread.new { second_result = service.stop }

      # The concurrent stop joins the round in progress instead of draining
      # C (or anything else) a second time.
      wait_until(description: "the concurrent stop waits on the round") do
        service.stop_waiters == 1
      end
      expect(snapshot(calls, :counts)[c]).to eq(1)

      c_gate << :continue
      first.join
      second.join

      # Round one reports A's own failure; B and C finished.
      expect(first_result).to eq(a => io_error)
      expect(first_result[a]).to be_a(IOError)
      expect(second_result).to eq(first_result)
      expect(snapshot(calls, :order)).to contain_exactly(a, b, c)
      expect(snapshot(calls, :counts).values).to all(eq(1))
      expect(service.monitoring.pending).to eq([a])

      expect(stop_events).to eq([nil])
      expect(service.monitoring.errors).to eq(a => io_error)
      expect(service.monitoring.stopped?).to be(false)
      expect(service.stopped?).to be(true)

      # A recovers: the retry drains A once more and sends no new command
      # to the subscriptions that already finished.
      behavior[a] = :ok

      expect(service.stop).to eq({})
      expect(service.monitoring.stopped?).to be(true)
      expect(service.monitoring.errors).to eq({})
      expect(snapshot(calls, :counts)).to eq(a => 2, b => 1, c => 1)
      expect(stop_events).to eq([nil])

      # A later stop of the finished service reports the empty result and
      # sends no command at all.
      expect(service.stop).to eq({})
      expect(snapshot(calls, :counts)).to eq(a => 2, b => 1, c => 1)
    end
  end

  context "when two monitors fail in the same round" do
    it "keeps both errors and leaves another service on the client usable" do
      a, b, _c = three_monitors
      first_error = IOError.new("first drain failure")
      second_error = IOError.new("second drain failure")
      intercept_drains(
        client,
        {a => :fail, b => :fail},
        errors: {a => first_error, b => second_error}
      )

      result = service.stop

      # Neither failure overwrites the other; both are reported.
      expect(result.keys).to contain_exactly(a, b)
      expect(result[a]).to equal(first_error)
      expect(result[b]).to equal(second_error)
      expect(service.monitoring.errors).to eq(a => first_error, b => second_error)
      expect(service.monitoring.stopped?).to be(false)

      # The failed service does not take the rest of the client with it:
      # another service on the same client still answers monitoring
      # requests and stops cleanly.
      response = client.request("$SRV.PING.bar.#{other_service.id}")
      expect(JSON.parse(response.data)).to include("name" => "bar")

      expect(other_service.stop).to eq({})
      expect(other_service.monitoring.stopped?).to be(true)
    end
  end
end
