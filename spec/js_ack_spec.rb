# frozen_string_literal: true

require "timeout"

# A connection stand-in for the final ack state machine. It records the final
# acks and progress notices it is given, and can hold the reply of the first
# request, or answer it with a timeout.
class JetStreamAckRecorder
  attr_reader :sent

  def initialize
    @sent = []
    @first_reply = nil
    @raise_on_first = false
  end

  # Holds the reply of the first request until the block is released.
  def hold_first_reply(started:, release:)
    @first_reply = proc do
      started << true
      release.pop
    end
    self
  end

  def timeout_first_reply!
    @raise_on_first = true
    self
  end

  def publish(subject, payload, _reply = nil, **_opts)
    @sent << [subject, payload]
    nil
  end

  def request(subject, payload, **opts)
    @sent << [subject, payload, opts[:timeout]]
    if @sent.size == 1
      raise NATS::Timeout.new("nats: timeout") if @raise_on_first

      @first_reply&.call
    end
    NATS::Msg.new(data: "+OK")
  end

  def final_acks
    @sent.reject { |entry| entry[1] == "+WPI" }
  end

  def progress_notices
    @sent.select { |entry| entry[1] == "+WPI" }
  end
end

describe "JetStream::Msg final ack" do
  def new_msg(nc)
    NATS::Msg.new(nc: nc, sub: Monitor.new, reply: "$JS.ACK.s.c.1.2.3.4.5", data: "x")
  end

  it "sends one final ack when a second attempt comes while the first is in flight" do
    started = Queue.new
    release = Queue.new
    nc = JetStreamAckRecorder.new.hold_first_reply(started: started, release: release)
    msg = new_msg(nc)

    acking = Thread.new { msg.ack_sync }
    Timeout.timeout(2) { started.pop }

    expect { msg.ack_sync }.to raise_error(NATS::JetStream::Error::MsgAckInProgress)
    expect { msg.in_progress }.to_not raise_error
    expect(msg).to be_ack_in_progress
    expect(msg).to_not be_acked

    release << true
    acking.join

    expect(nc.final_acks.size).to eql(1)
    expect(nc.progress_notices.size).to eql(1)
    expect { msg.ack_sync }.to raise_error(NATS::JetStream::Error::MsgAlreadyAckd)
    expect(msg).to be_acked
    expect(msg).to_not be_ack_in_progress
  end

  it "allows the ack to be sent again after a synchronous timeout" do
    nc = JetStreamAckRecorder.new.timeout_first_reply!
    msg = new_msg(nc)

    expect { msg.ack_sync(timeout: 0.01) }.to raise_error(NATS::Timeout)
    expect(msg).to_not be_acked
    expect(msg).to_not be_ack_in_progress

    expect { msg.ack_sync }.to_not raise_error
    expect(msg).to be_acked
    expect { msg.ack_sync }.to raise_error(NATS::JetStream::Error::MsgAlreadyAckd)
  end

  it "does not let a late reply of a superseded attempt acknowledge the message" do
    msg = new_msg(JetStreamAckRecorder.new)

    superseded = msg.send(:claim_final_ack!)
    msg.send(:resolve_final_ack, superseded, false)
    current = msg.send(:claim_final_ack!)

    # The receipt of the attempt that gave the final ack back arrives late.
    msg.send(:resolve_final_ack, superseded, true)

    expect(msg).to_not be_acked
    expect(msg).to be_ack_in_progress

    msg.send(:resolve_final_ack, current, true)
    expect(msg).to be_acked
    expect(msg).to_not be_ack_in_progress
  end

  it "keeps a superseded late reply from turning a newer round into success" do
    msg = new_msg(JetStreamAckRecorder.new)

    superseded = msg.send(:claim_final_ack!)
    msg.send(:resolve_final_ack, superseded, false)
    current = msg.send(:claim_final_ack!)

    # The newer round gets no definite result and gives the final ack back;
    # then the old receipt arrives. It must not mark the message acknowledged.
    msg.send(:resolve_final_ack, current, false)
    msg.send(:resolve_final_ack, superseded, true)

    expect(msg).to_not be_acked
    expect(msg).to_not be_ack_in_progress
  end

  it "lets only one of ACK, NAK and TERM win the race" do
    nc = JetStreamAckRecorder.new
    msg = new_msg(nc)

    holder = msg.send(:claim_final_ack!)
    [:nak, :term, :ack_sync].each do |final|
      expect { msg.send(final) }.to raise_error(NATS::JetStream::Error::MsgAckInProgress)
    end

    # None of the losing attempts reached the connection.
    expect(nc.final_acks).to be_empty
    expect { msg.in_progress }.to_not raise_error

    msg.send(:resolve_final_ack, holder, true)
    expect(msg).to be_acked
  end

  it "lets other messages be acknowledged on their own" do
    nc = JetStreamAckRecorder.new
    in_flight = new_msg(nc)
    other = new_msg(nc)

    holder = in_flight.send(:claim_final_ack!)

    expect { other.ack_sync }.to_not raise_error
    expect(other).to be_acked
    expect(in_flight).to_not be_acked

    in_flight.send(:resolve_final_ack, holder, true)
    expect(in_flight).to be_acked
  end

  it "keeps sending progress notices after the message was acknowledged" do
    nc = JetStreamAckRecorder.new
    msg = new_msg(nc)

    msg.ack
    expect { msg.in_progress }.to_not raise_error
    expect(nc.progress_notices.size).to eql(1)
  end

  it "still sends a NAK or TERM after a timed out attempt" do
    nc = JetStreamAckRecorder.new.timeout_first_reply!
    msg = new_msg(nc)

    expect { msg.nak(timeout: 0.01) }.to raise_error(NATS::Timeout)
    expect(msg).to_not be_acked

    expect { msg.term }.to_not raise_error
    expect(msg).to be_acked
    expect(nc.final_acks.map { |entry| entry[1] }).to eql(["-NAK", "+TERM"])
  end
end
