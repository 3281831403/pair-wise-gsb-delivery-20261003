# frozen_string_literal: true

require_relative "support/fake_nats_broker"

describe "Client - request_msg with a reusable Msg template" do
  let(:broker) { FakeNatsBroker.new }

  before do
    broker.start
    @nc = NATS::IO::Client.new
    @nc.connect(servers: [broker.uri], reconnect: false, ping_interval: 60)
  end

  after do
    @nc&.close
    broker.stop
  end

  def resp_map
    @nc.instance_variable_get(:@resp_map) || {}
  end

  # Drives request/response for requests on subject by answering each published
  # request on the reply inbox it carried. Stops once expected replies are sent.
  # The returned queue is pushed once the responder is already blocked waiting
  # for the first publish, so callers can avoid a responder startup race.
  # offset skips publishes recorded before the responder was created, so a stale
  # request (for example one that timed out) is never answered by mistake.
  def answer_requests(subject, expected, payload: "ok", timeout: 5, offset: broker.publishes_count)
    ready = Queue.new
    consumer = broker.consumer(subject: subject, offset: offset)
    thread = Thread.new do
      ready << :ready
      expected.times do
        pub = consumer.next_publish(timeout: timeout)
        broker.deliver(pub.reply, payload)
      end
    end
    ready.pop
    thread
  end

  it "isolates two overlapping requests: a failed first write never unwinds the second registration" do
    template = NATS::Msg.new(subject: "work", reply: "keep", data: nil,
      header: {"X-Job" => "reusable"})

    first_error = nil
    first_inbox = nil
    second_response = nil

    # The first request registers its waiter, then fails while writing the
    # request itself; the second overlapping request writes normally.
    pub_attempts = 0
    allow(@nc).to receive(:send_command).and_wrap_original do |original, command|
      if command.start_with?("PUB ", "HPUB ")
        pub_attempts += 1
        if pub_attempts == 1
          first_inbox = command.split[2]
          raise NATS::IO::ConnectionClosedError, "nats: simulated broken write"
        end
      end
      original.call(command)
    end

    responder = answer_requests("work", 1, payload: "second-result")

    first = Thread.new do
      @nc.request_msg(template, timeout: 2)
    rescue StandardError => e
      first_error = e
    end

    # Wait until the failed first request has registered and cleaned up, so the
    # second request truly overlaps a request that already held a waiter.
    wait_until { resp_map.empty? && !first_inbox.nil? && first_error }

    second = Thread.new { second_response = @nc.request_msg(template, timeout: 2) }

    expect(first.join(5)).to_not be_nil
    expect(second.join(5)).to_not be_nil
    expect(responder.join(5)).to_not be_nil

    expect(first_error).to be_a(NATS::IO::ConnectionClosedError)
    expect(second_response).to_not be_nil
    expect(second_response.data).to eql("second-result")

    # Each request used its own ephemeral inbox.
    second_inbox = broker.published.find { |p| p.subject == "work" }.reply
    expect(first_inbox).to start_with("_INBOX.")
    expect(second_inbox).to start_with("_INBOX.")
    expect(first_inbox).to_not eql(second_inbox)

    # The public template keeps its original reply, nil payload and headers.
    expect(template.reply).to eql("keep")
    expect(template.data).to be_nil
    expect(template.header).to eql({"X-Job" => "reusable"})
    expect(template.subject).to eql("work")

    # Both waiters are gone: the failed one cleaned only its own token, and the
    # successful one removed its token after reading its response.
    expect(resp_map.keys).to eql([])

    # A late receipt for the first inbox is not handed to the second request and
    # does not re-create an entry in the response map.
    broker.deliver(first_inbox, "late-for-first")
    sleep 0.1
    expect(resp_map.keys).to eql([])
    expect(second_response.data).to eql("second-result")
  end

  it "reclaims the waiter entry across a real timeout and a following success on the same template" do
    template = NATS::Msg.new(subject: "slow", reply: "keep", data: nil)
    baseline = resp_map.keys.size

    # Nothing answers this subject, so the request times out for real.
    expect do
      @nc.request_msg(template, timeout: 0.05)
    end.to raise_error(NATS::Timeout)

    expect(template.reply).to eql("keep")
    expect(template.data).to be_nil
    expect(resp_map.keys.size).to eql(baseline)

    # Reuse the very same template for a successful request.
    responder = answer_requests("slow", 1, payload: "ok-after-timeout")
    response = @nc.request_msg(template, timeout: 2)
    expect(responder.join(5)).to_not be_nil

    expect(response.data).to eql("ok-after-timeout")
    expect(resp_map.keys.size).to eql(baseline)
    expect(template.reply).to eql("keep")
    expect(template.data).to be_nil
  end

  it "shows the untouched template to parallel workers while their requests are in flight" do
    template = NATS::Msg.new(subject: "parallel", reply: "keep", data: nil,
      header: {"X-Job" => "reusable"})

    observations = Queue.new

    # Answer each parallel request through its own inbox. The responder is
    # already blocked waiting before any worker publishes.
    responder = answer_requests("parallel", 4, payload: "parallel-ok")

    workers = 4.times.map do
      Thread.new do
        observations << {
          reply: template.reply,
          data: template.data,
          header: template.header.dup
        }
        @nc.request_msg(template, timeout: 5)
      end
    end

    responses = workers.map { |t| t.join(5).value }
    expect(responder.join(5)).to_not be_nil

    expect(responses.size).to eql(4)
    expect(responses).to all(be_a(NATS::Msg))
    expect(responses.map(&:data)).to all(eql("parallel-ok"))

    seen = []
    seen << observations.pop until observations.empty?
    expect(seen.size).to eql(4)
    seen.each do |obs|
      expect(obs[:reply]).to eql("keep")
      expect(obs[:data]).to be_nil
      expect(obs[:header]).to eql({"X-Job" => "reusable"})
    end

    expect(template.reply).to eql("keep")
    expect(template.data).to be_nil
    expect(template.header).to eql({"X-Job" => "reusable"})

    # Every worker used a distinct inbox on the wire.
    inboxes = broker.published.select { |p| p.subject == "parallel" }.map(&:reply)
    expect(inboxes.size).to eql(4)
    expect(inboxes.uniq.size).to eql(4)
  end

  it "encodes a nil payload as an empty one and still matches the normal reply" do
    template = NATS::Msg.new(subject: "nil-payload", reply: "keep", data: nil)
    responder = answer_requests("nil-payload", 1, payload: "")

    response = @nc.request_msg(template, timeout: 2)
    expect(responder.join(5)).to_not be_nil

    expect(response).to be_a(NATS::Msg)
    expect(response.data).to eql("")
    expect(template.data).to be_nil
    expect(template.reply).to eql("keep")

    sent = broker.published.find { |p| p.subject == "nil-payload" }
    expect(sent.data).to eql("")
    expect(sent.reply).to start_with("_INBOX.")
  end

  it "reuses a header template on the HPUB path without mutating it" do
    template = NATS::Msg.new(subject: "headed", reply: "keep", data: "body",
      header: {"X-Job" => "reusable", "X-Attempt" => "0"})
    original_header = template.header.dup
    responder = answer_requests("headed", 2, payload: "headed-ok")

    2.times do
      response = @nc.request_msg(template, timeout: 2)
      expect(response.data).to eql("headed-ok")
    end
    expect(responder.join(5)).to_not be_nil

    # Both frames carried the template headers and their own inboxes.
    sent = broker.published.select { |p| p.subject == "headed" }
    expect(sent.size).to eql(2)
    sent.each do |pub|
      expect(pub.header).to eql(original_header)
      expect(pub.data).to eql("body")
      expect(pub.reply).to start_with("_INBOX.")
    end
    expect(sent.map(&:reply).uniq.size).to eql(2)

    # The shared header object and the other fields are untouched.
    expect(template.header).to eql(original_header)
    expect(template.header.object_id).to_not eql(sent.first.header.object_id)
    expect(template.reply).to eql("keep")
    expect(template.data).to eql("body")
  end

  it "keeps the historical reply and receipt format when using the other request entry points" do
    # Asynchronous callback form: returns the ephemeral subscription and keeps
    # using its own per-request inbox, independent of the response mux.
    async_subject = "legacy-async"
    received_async = Queue.new
    sub = @nc.request(async_subject, "payload", timeout: 2) do |msg|
      received_async << msg
    end
    expect(sub).to be_a(NATS::Subscription)

    async_pub = broker.consumer(subject: async_subject).next_publish
    expect(async_pub.reply).to start_with("_INBOX.")
    broker.deliver(async_pub.reply, "legacy-async")
    async_msg = received_async.pop
    expect(async_msg.data).to eql("legacy-async")

    # Synchronous old-style request on its own subject: returns a NATS::Msg receipt.
    sync_subject = "legacy-sync"
    ready = Queue.new
    sync_consumer = broker.consumer(subject: sync_subject)
    responder = Thread.new do
      ready << :ready
      pub = sync_consumer.next_publish
      broker.deliver(pub.reply, "legacy-sync")
    end
    ready.pop

    response = @nc.old_request(sync_subject, "payload", timeout: 2)
    expect(responder.join(5)).to_not be_nil

    expect(response).to be_a(NATS::Msg)
    expect(response.data).to eql("legacy-sync")
    # Replies from the broker carry no further reply-to of their own.
    expect(response.reply).to be_nil
  end
end
