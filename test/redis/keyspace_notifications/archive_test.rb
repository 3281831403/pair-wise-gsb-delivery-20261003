# frozen_string_literal: true

# Pure, connectionless unit tests: every notification is parsed locally from a
# legal wire shape via the binary-safe Parser — no server, no pub/sub socket. The
# Archive never re-parses a key itself, so the binary-key case reuses the parser's
# existing semantics unchanged.
$LOAD_PATH.unshift(File.expand_path("../../../lib", __dir__))

require "minitest/autorun"
require "redis"

class TestKeyspaceNotificationsArchive < Minitest::Test
  PARSER = Redis::KeyspaceNotifications::Parser
  CHANNELS = Redis::KeyspaceNotifications::Channels
  Archive = Redis::KeyspaceNotifications::Archive

  # The same underlying update arriving in its two classic shapes: the keyspace
  # channel carries the event as payload, the keyevent channel carries the key.
  def keyspace_notification(key = "counter", event = "incr", pattern = "__keyspace@0__:*")
    PARSER.parse(CHANNELS.keyspace(key), event, pattern: pattern)
  end

  def keyevent_notification(key = "counter", event = "incr", pattern = "__keyevent@0__:*")
    PARSER.parse(CHANNELS.keyevent(event), key, pattern: pattern)
  end

  def test_records_family_and_matched_declarations
    archive = Archive.new
    notification = keyspace_notification

    entry = archive.record(notification, declarations: ["__keyspace@0__:*", "__keyspace@0__:counter"])

    assert_equal 1, archive.entry_count
    assert_equal 1, archive.observation_count
    assert_equal [:keyspace], entry.families
    assert_equal ["__keyspace@0__:*", "__keyspace@0__:counter"], entry.declarations
    assert_equal :unconfirmed, entry.status
    assert entry.correlation_unknown?
  end

  def test_defaults_declarations_to_the_notification_pattern
    archive = Archive.new
    notification = keyspace_notification

    entry = archive.record(notification)

    assert_equal ["__keyspace@0__:*"], entry.declarations
  end

  def test_two_shapes_with_explicit_token_correlate_as_one_update
    archive = Archive.new
    first = archive.record(keyspace_notification, delivery: "dlv-1")
    second = archive.record(keyevent_notification, delivery: "dlv-1")

    assert_equal first.id, second.id
    assert_equal 1, archive.entry_count
    assert_equal 2, archive.observation_count
    assert_equal 1, archive.confirmed_update_count
    assert second.correlated?
    assert_equal [:keyspace, :keyevent], second.families
    assert_equal %w[counter], second.observations.map { |observation| observation.notification.key }.uniq
    assert_equal [0, 1], second.evidence[:sequences]
    assert_equal :shared_delivery_token, second.evidence[:basis]
    assert_equal "dlv-1", second.delivery
  end

  def test_identical_text_without_corroboration_stays_independent
    archive = Archive.new
    correlated = archive.record(keyspace_notification, delivery: "dlv-1")
    archive.record(keyevent_notification, delivery: "dlv-1")

    # Same key, same event text, but no token and therefore no shared source.
    later = archive.record(keyspace_notification)

    assert_equal correlated.id, archive.entries.first.id
    refute_equal correlated.id, later.id
    assert_equal 2, archive.entry_count
    assert_equal 3, archive.observation_count
    assert_equal 1, archive.confirmed_update_count
    assert_predicate later, :correlation_unknown?
    assert_equal :unconfirmed, later.status
    assert_nil later.delivery
    assert_equal :none, later.evidence[:basis]
  end

  def test_legitimate_repeated_updates_are_never_deduped_by_text_or_time
    archive = Archive.new

    first = archive.record(keyspace_notification)
    second = archive.record(keyspace_notification)

    refute_equal first.id, second.id
    assert_equal 2, archive.entry_count
    assert_equal 2, archive.observation_count
    assert_equal 0, archive.confirmed_update_count
  end

  def test_lone_marked_observation_is_not_a_confirmed_update
    archive = Archive.new

    entry = archive.record(keyspace_notification, delivery: "orphan-token")

    assert_equal :marked, entry.status
    assert_predicate entry, :correlation_unknown?
    assert_equal 0, archive.confirmed_update_count
    assert_equal "orphan-token", entry.delivery
  end

  def test_delivery_tokens_are_scoped_to_a_round
    archive = Archive.new
    before = archive.record(keyspace_notification, delivery: "same-token")

    archive.begin_round
    after = archive.record(keyevent_notification, delivery: "same-token")

    refute_equal before.id, after.id
    assert_equal 2, archive.entry_count
    assert_equal 0, before.round
    assert_equal 1, after.round
    assert_equal 1, before.observations.length
    assert_equal 1, after.observations.length
    assert_equal [0, 1], archive.rounds
  end

  def test_reconnect_does_not_reuse_stale_evidence_and_keeps_rounds_traceable
    archive = Archive.new
    archive.record(keyspace_notification, delivery: "dlv-9")
    archive.record(keyevent_notification, delivery: "dlv-9") # confirmed single update in round 0
    first_round = archive.entries(0).first

    archive.begin_round
    # A post-reconnect observation reusing the pre-reconnect token has no shared
    # source across the boundary and must open its own entry rather than merge.
    second_round = archive.record(keyspace_notification, delivery: "dlv-9")

    assert_equal 2, archive.entry_count
    assert first_round.correlated?
    refute second_round.correlated?
    assert_equal :marked, second_round.status
    assert_equal [first_round], archive.entries(0)
    assert_equal [second_round], archive.entries(1)
    assert_equal 2, archive.all_entries.length
    assert_equal [2], second_round.evidence[:sequences]
  end

  def test_each_round_is_independently_auditable
    archive = Archive.new
    archive.record(keyspace_notification("a"), delivery: "t1")
    archive.record(keyevent_notification("a"), delivery: "t1")
    archive.begin_round
    archive.record(keyspace_notification("b"))
    archive.record(keyspace_notification("b"))

    assert_equal [0, 1], archive.rounds
    assert_equal 1, archive.entries(0).length
    assert_equal 2, archive.entries(1).length
    assert_equal 3, archive.entry_count
    assert_equal 4, archive.observation_count
    assert_equal 1, archive.confirmed_update_count
  end

  def test_binary_key_with_raw_delimiter_bytes_uses_parser_semantics
    archive = Archive.new
    key = "a:b|c,d\ne\x00\xff".b
    subkey = "f|g:h,i\nj".b
    channel = CHANNELS.subkeyspace(key)
    payload = "hset|#{subkey.bytesize}:#{subkey}".b
    notification = PARSER.parse(channel, payload)

    entry = archive.record(notification, delivery: "bin-1")

    assert_equal key, entry.key
    assert_equal :subkeyspace, entry.families.first
    assert_equal [subkey], entry.observations.first.notification.subkeys
    # A second binary observation carrying the same explicit token still correlates.
    other = archive.record(PARSER.parse(CHANNELS.subkeyevent("hset"), "#{key.bytesize}:#{key}|#{subkey.bytesize}:#{subkey}"),
                           delivery: "bin-1")
    assert_equal entry.id, other.id
    assert other.correlated?
  end

  def test_record_message_parses_and_archives_a_legal_notification
    archive = Archive.new

    entry = archive.record_message(CHANNELS.keyspace("k"), "set", pattern: CHANNELS.keyspace("*"))

    refute_nil entry
    assert_equal :keyspace, entry.families.first
    assert_equal "k", entry.key
    assert_equal 1, archive.observation_count
  end

  def test_record_message_ignores_non_notification_channels
    archive = Archive.new

    assert_nil archive.record_message("plain:channel", "hello")
    assert_equal 0, archive.observation_count
  end

  def test_record_rejects_non_notifications
    archive = Archive.new

    assert_raises(ArgumentError) { archive.record("not a notification") }
  end

  def test_returned_objects_are_frozen_and_inputs_are_not_mutated
    archive = Archive.new
    token = +"dlv-x"
    declaration = +"__keyspace@0__:*"
    notification = keyspace_notification

    entry = archive.record(notification, delivery: token, declarations: [declaration])

    refute_predicate token, :frozen?
    refute_predicate declaration, :frozen?
    assert_predicate entry, :frozen?
    assert_predicate entry.observations.first, :frozen?
    assert_predicate entry.observations.first.declarations, :frozen?
    assert_predicate entry.observations.first.delivery, :frozen?
  end

  def test_unknown_round_raises
    archive = Archive.new

    assert_raises(ArgumentError) { archive.entries(7) }
  end
end
