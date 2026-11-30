# frozen_string_literal: true

# The conditional purge of a KV key, against a local JetStream stand-in:
# the stream, not the client, compares the revision it is given with the
# one of the key, as it stores the purge marker.
describe "KeyValue conditional purge" do
  let(:stream) { KVStreamDouble.new("$KV.TEST.") }

  let(:kv) do
    NATS::KeyValue.new(
      name: "TEST", stream: "KV_TEST", pre: "$KV.TEST.",
      js: stream, direct: false
    )
  end

  it "refuses to purge a revision that is no longer the latest" do
    stream.put("key", "v1")    # revision 1
    stream.put("key", "v2")    # revision 2
    stream.put("other", "x")   # revision 3
    stream.put("key", "v3")    # revision 4, as read
    expect(stream.last_revision("key")).to eql(4)

    # Another writer commits revision 5 before the purge is sent.
    stream.put("key", "v4")
    expect(stream.last_revision("key")).to eql(5)

    expect do
      kv.purge("key", last: 4)
    end.to raise_error NATS::KeyValue::KeyWrongLastSequenceError

    # The stream compared the revision and refused the marker, so the
    # latest value is still there and the other key is untouched.
    expect(stream.latest("key")[:value]).to eql("v4")
    expect(stream.latest("key")[:seq]).to eql(5)
    expect(stream.count("key")).to eql(4)
    expect(stream.latest("other")[:value]).to eql("x")
  end

  it "sends the purge marker and the rollup with the revision to compare" do
    stream.put("key", "v1")
    stream.put("other", "x")

    ack = kv.purge("key", last: 1)
    expect(ack.seq).to eql(3)

    sent = stream.messages.last[:header]
    expect(sent["KV-Operation"]).to eql("PURGE")
    expect(sent["Nats-Rollup"]).to eql("sub")
    expect(sent["Nats-Expected-Last-Subject-Sequence"]).to eql("1")

    # The marker replaced the key's history, and only that key's.
    expect(stream.count("key")).to eql(1)
    expect(stream.messages.last[:header]["KV-Operation"]).to eql("PURGE")
    expect(stream.latest("key")).to be_nil
    expect(stream.latest("other")[:value]).to eql("x")
  end

  it "purges when retried with the revision that is now the latest" do
    stream.put("key", "v1")
    stream.put("key", "v2")
    stream.put("key", "v3")
    stream.put("key", "v4")    # read revision 4
    stream.put("key", "v5")

    expect do
      kv.purge("key", last: 4)
    end.to raise_error NATS::KeyValue::KeyWrongLastSequenceError

    # Retried against the revision that won the race.
    ack = kv.purge("key", last: 5)
    expect(ack.seq).to eql(6)
    expect(stream.messages.last[:header]["KV-Operation"]).to eql("PURGE")
    expect(stream.count("key")).to eql(1)
  end

  it "reports an unknown outcome when the ack of the marker is lost" do
    stream.put("key", "v1")
    stream.put("key", "v2")
    stream.put("key", "v3")
    stream.put("key", "v4")    # read revision 4

    # The request reaches the stream, which stores the marker, but the
    # ack is lost on the way back.
    stream.lose_next_ack

    expect do
      kv.purge("key", last: 4)
    end.to raise_error NATS::KeyValue::KeyPurgeIndeterminateError

    # The marker was stored, only its ack was lost.
    expect(stream.messages.last[:header]["KV-Operation"]).to eql("PURGE")
    expect(stream.last_revision("key")).to eql(5)

    # The application now re-creates the key at a later revision.
    stream.put("key", "recreated")
    expect(stream.last_revision("key")).to eql(6)

    # Repeating the original revision is refused, so the recreated value
    # is not purged by the retry.
    expect do
      kv.purge("key", last: 4)
    end.to raise_error NATS::KeyValue::KeyWrongLastSequenceError
    expect(stream.latest("key")[:value]).to eql("recreated")
    expect(stream.count("key")).to eql(2)
  end

  it "confirms a retry with the same id on a stream that dedupes above it" do
    # On a replicated stream the duplicate id is checked above the stream,
    # so the retry of the marker is acked as a duplicate of it.
    stream = KVStreamDouble.new("$KV.TEST.", clustered: true)
    kv = NATS::KeyValue.new(
      name: "TEST", stream: "KV_TEST", pre: "$KV.TEST.",
      js: stream, direct: false
    )

    stream.put("key", "v1")
    stream.put("key", "v2")
    stream.put("key", "v3")
    stream.put("key", "v4")    # read revision 4

    stream.lose_next_ack
    expect do
      kv.purge("key", last: 4, msg_id: "purge-key-4")
    end.to raise_error NATS::KeyValue::KeyPurgeIndeterminateError

    # The retry with the same id and revision is acked as a duplicate of
    # the marker the stream stored the first time: the key's revision does
    # not move, and its history stays rolled up.
    ack = kv.purge("key", last: 4, msg_id: "purge-key-4")
    expect(ack.duplicate).to be(true)
    expect(ack.seq).to eql(5)
    expect(stream.last_revision("key")).to eql(5)
    expect(stream.count("key")).to eql(1)

    # A value created after the marker is not purged by a further retry of
    # the same id: it is acked as the duplicate of the marker, which does
    # not store anything.
    stream.put("key", "recreated")
    again = kv.purge("key", last: 4, msg_id: "purge-key-4")
    expect(again.duplicate).to be(true)
    expect(stream.latest("key")[:value]).to eql("recreated")
    expect(stream.last_revision("key")).to eql(6)
  end

  it "refuses a retry with the same id on a stream that checks it after" do
    # On a single-server stream the revision is checked as the stream
    # stores the message, before the duplicate id, so the retry of the
    # marker is refused: its own marker moved the key's revision.
    stream.put("key", "v1")
    stream.put("key", "v2")
    stream.put("key", "v3")
    stream.put("key", "v4")    # read revision 4

    stream.lose_next_ack
    expect do
      kv.purge("key", last: 4, msg_id: "purge-key-4")
    end.to raise_error NATS::KeyValue::KeyPurgeIndeterminateError
    expect(stream.count("key")).to eql(1)

    # The retry is turned away by the revision check, not confirmed: the
    # outcome of the first attempt stays unknown to the caller.
    expect do
      kv.purge("key", last: 4, msg_id: "purge-key-4")
    end.to raise_error NATS::KeyValue::KeyWrongLastSequenceError
    expect(stream.count("key")).to eql(1)
  end

  it "distinguishes a revision conflict from a failed send" do
    stream.put("key", "v1")
    stream.put("key", "v2")

    # Refused by the stream: a definite revision conflict.
    expect do
      kv.purge("key", last: 1)
    end.to raise_error NATS::KeyValue::KeyWrongLastSequenceError

    # The send failed, so the outcome is unknown: the marker may have been
    # stored, with only its ack lost.
    stream.fail_next_publish
    expect do
      kv.purge("key", last: 2)
    end.to raise_error NATS::KeyValue::KeyPurgeIndeterminateError
    expect(stream.latest("key")[:value]).to eql("v2")

    # The two errors are distinct, and the unknown one tells that the
    # request may have been applied.
    conflict = NATS::KeyValue::KeyWrongLastSequenceError.new("wrong last sequence: 2")
    unknown = NATS::KeyValue::KeyPurgeIndeterminateError.new(
      key: "key", last: 2, cause_class: "NATS::IO::Timeout", message: "nats: timeout"
    )
    expect(unknown).not_to be_a(NATS::KeyValue::KeyWrongLastSequenceError)
    expect(conflict).not_to be_a(NATS::KeyValue::KeyPurgeIndeterminateError)
    expect(unknown.indeterminate?).to be(true)
    expect(unknown.to_s).to include("unknown outcome")
    expect(unknown.to_s).to include("revision 2")
  end

  it "keeps the existing behaviour when no revision is given" do
    stream.put("key", "v1")
    stream.put("key", "v2")

    ack = kv.purge("key")
    expect(ack.seq).to eql(3)

    sent = stream.messages.last[:header]
    expect(sent["KV-Operation"]).to eql("PURGE")
    expect(sent["Nats-Rollup"]).to eql("sub")
    expect(sent).not_to have_key("Nats-Expected-Last-Subject-Sequence")
    expect(stream.count("key")).to eql(1)
  end

  it "still raises the transport error for an unconditional purge" do
    stream.put("key", "v1")
    stream.fail_next_publish

    # Unconditional purges keep the error they used to raise.
    expect { kv.purge("key") }.to raise_error NATS::IO::Timeout
  end
end
