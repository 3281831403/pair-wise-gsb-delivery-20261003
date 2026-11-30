# frozen_string_literal: true

# A stand-in for the publish side of a KV stream's JetStream API, which
# checks each message the way nats-server does when it stores one.
#
# It compares the revision in Nats-Expected-Last-Subject-Sequence with the
# revision of the last message of the subject, and refuses the message with
# err_code 10071 if they differ. It also recognizes a repeated message id
# and acks it as a duplicate of the stored message instead of storing it
# again. Only then does it store the message, rolling up the earlier
# messages of the subject for "Nats-Rollup: sub": a purge marker replaces
# the history of its key, and leaves the messages of other keys alone.
#
# The order of the two checks is the server's, and it decides what a retry
# of a purge marker sees:
#
# - On a single-server stream the revision is checked first, as the stream
#   stores the message, so a retry of the marker with the revision it was
#   given is refused: the marker moved the key's revision.
# - On a clustered stream the duplicate id is checked above the stream,
#   before the revision, so the same retry is acked as a duplicate of the
#   marker.
#
# Either way a retry cannot purge a value that was re-created after the
# marker: the revision it gives no longer matches.
#
# Faults model the transport: a message stored with its ack lost, or a
# request that never reached the stream.
class KVStreamDouble
  attr_reader :last_seq, :messages

  def initialize(prefix, clustered: false)
    @prefix = prefix
    @clustered = clustered
    @last_seq = 0
    @messages = []
    @msg_ids = {}
    @faults = {}
  end

  # lose_next_ack stores the next message, then raises instead of acking
  # it, as when the ack is lost on the way back.
  def lose_next_ack(error = NATS::IO::Timeout.new("nats: timeout"))
    @faults[:lost_ack] = error
    self
  end

  # fail_next_publish raises before the next message is stored, as when the
  # request never reached the stream.
  def fail_next_publish(error = NATS::IO::Timeout.new("nats: timeout"))
    @faults[:error] = error
    self
  end

  def publish(subject, payload = "", **params)
    key = subject.delete_prefix(@prefix)
    hdr = params[:header] || {}
    # A request that never reached the stream fails before anything is
    # stored.
    raise(@faults.delete(:error)) if @faults[:error]

    # A clustered stream recognizes a repeated id above the stream, before
    # the stream compares anything.
    if @clustered && (ack = ack_duplicate(hdr))
      return ack
    end

    check_expected_revision(key, hdr)

    # A single-server stream recognizes a repeated id after the revision
    # check.
    if !@clustered && (ack = ack_duplicate(hdr))
      return ack
    end

    store(key, payload, hdr)

    # The message is stored; only its ack is lost on the way back.
    raise(@faults.delete(:lost_ack)) if @faults[:lost_ack]

    PubAck.new(stream: "KV_TEST", seq: @last_seq, duplicate: false)
  end

  # put stores a value, as another writer would.
  def put(key, value)
    publish("#{@prefix}#{key}", value)
  end

  # last_revision returns the sequence of the last message of the key, or
  # 0 when it has none.
  def last_revision(key)
    entry = @messages.reverse.find { |m| m[:key] == key }
    entry.nil? ? 0 : entry[:seq]
  end

  # latest returns the last message of the key, unless it is a purge marker.
  def latest(key)
    entry = @messages.reverse.find { |m| m[:key] == key }
    entry unless entry.nil? || entry[:header]["KV-Operation"] == "PURGE"
  end

  # count returns the number of stored messages of the key.
  def count(key)
    @messages.count { |m| m[:key] == key }
  end

  PubAck = Struct.new(:stream, :seq, :duplicate, keyword_init: true)

  private

  # ack_duplicate returns the ack of the stored message with the id of the
  # message, if there is one, as the stream does for a retry.
  def ack_duplicate(hdr)
    msg_id = hdr["Nats-Msg-Id"]
    return nil if msg_id.nil?
    stored = @msg_ids[msg_id]
    return nil if stored.nil?
    PubAck.new(stream: "KV_TEST", seq: stored, duplicate: true)
  end

  def check_expected_revision(key, hdr)
    expected = hdr["Nats-Expected-Last-Subject-Sequence"]
    return if expected.nil?
    rev = last_revision(key)
    return if expected.to_i == rev
    raise NATS::JetStream::Error::BadRequest.new(
      code: 400, err_code: 10071,
      description: "wrong last sequence: #{rev}"
    )
  end

  def store(key, payload, hdr)
    @last_seq += 1
    @messages.reject! { |m| m[:key] == key } if hdr["Nats-Rollup"] == "sub"
    @messages << {key: key, seq: @last_seq, value: payload, header: hdr}
    @msg_ids[hdr["Nats-Msg-Id"]] = @last_seq if hdr["Nats-Msg-Id"]
  end
end
