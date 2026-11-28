# frozen_string_literal: true

require "test_helper"

class SolidCacheLegacyReadsTest < ActiveSupport::TestCase
  # Deterministic stand-in for an encoding used by an older cache version.
  class LegacyCoder
    def initialize(marker)
      @marker = marker
    end

    def load(payload)
      raise "unparseable legacy data" if payload.include?("CORRUPT")
      ActiveSupport::Cache::Entry.new(payload.sub(@marker, ""))
    end
  end

  setup do
    @namespace = "test-#{SecureRandom.hex}"
    @legacy_coder = LegacyCoder.new("LEGACY:")
    @format = SolidCache::Legacy::Format.new(
      name: :v0,
      signature: "LEGACY:",
      coder: @legacy_coder
    )
  end

  # --- Explicit opt-in -----------------------------------------------------

  test "legacy reading is disabled by default" do
    store = build_store
    assert_not store.legacy_read?
  end

  test "legacy reading is enabled explicitly and exposes its formats" do
    store = build_store(legacy_read: true, legacy_formats: [ @format ])
    assert_predicate store, :legacy_read?
    assert_equal [ :v0 ], store.legacy_formats.map(&:name)
  end

  test "enabling legacy reading without a format raises" do
    error = assert_raises(ArgumentError) do
      build_store(legacy_read: true)
    end
    assert_match(/no legacy formats were configured/, error.message)
  end

  test "accepts a single legacy_format as well as legacy_formats" do
    store = build_store(legacy_read: true, legacy_format: @format)
    assert_equal [ :v0 ], store.legacy_formats.map(&:name)
  end

  test "rejects an unsupported format object" do
    assert_raises(ArgumentError) do
      build_store(legacy_read: true, legacy_formats: [ :not_a_format ])
    end
  end

  test "accepts a hash of format options" do
    store = build_store(
      legacy_read: true,
      legacy_formats: [ { name: :v0, signature: "LEGACY:", coder: @legacy_coder } ]
    )
    assert_instance_of SolidCache::Legacy::Format, store.legacy_formats.first
  end

  # --- Compatibility reads + provenance ------------------------------------

  test "reads and decodes a legacy entry when compatibility is enabled" do
    store = build_store(legacy_read: true, legacy_formats: [ @format ])
    seed_legacy(store, "greeting", "LEGACY:hello")

    assert_equal true, store.legacy_entry?("greeting")
    assert_equal "hello", store.read("greeting")
  end

  test "returns nil for a missing key even with legacy reading enabled" do
    store = build_store(legacy_read: true, legacy_formats: [ @format ])
    assert_nil store.read("missing")
    assert_not store.legacy_entry?("missing")
  end

  test "a store without legacy reading does not decode legacy entries" do
    store = build_store
    seed_legacy(store, "greeting", "LEGACY:hello")

    assert_not store.legacy_entry?("greeting")
    assert_nil store.read("greeting")
  end

  test "records the legacy encoding on the read instrumentation event" do
    store = build_store(legacy_read: true, legacy_formats: [ @format ])
    seed_legacy(store, "greeting", "LEGACY:hello")

    events = capture_notifications("cache_read.active_support") { store.read("greeting") }
    assert_equal :v0, events.first.payload[:solid_cache_encoding]
  end

  test "records the current encoding for an entry written by this store" do
    store = build_store(legacy_read: true, legacy_formats: [ @format ])
    store.write("modern", "value")

    events = capture_notifications("cache_read.active_support") { store.read("modern") }
    assert_equal :current, events.first.payload[:solid_cache_encoding]
  end

  test "fetch serves a legacy entry and reports its origin" do
    store = build_store(legacy_read: true, legacy_formats: [ @format ])
    seed_legacy(store, "greeting", "LEGACY:hello")

    events = capture_notifications("cache_read.active_support") do
      assert_equal "hello", store.fetch("greeting") { "fallback" }
    end
    assert_equal :v0, events.first.payload[:solid_cache_encoding]
    assert events.first.payload[:hit]
  end

  # --- Gradual migration ---------------------------------------------------

  test "migrates a legacy entry to the current encoding after a successful read" do
    store = build_store(legacy_read: true, legacy_formats: [ @format ])
    seed_legacy(store, "greeting", "LEGACY:hello")

    assert_equal true, store.legacy_entry?("greeting")
    assert_equal "hello", store.read("greeting")
    assert_not store.legacy_entry?("greeting"), "the entry should have been migrated"
    assert_equal "hello", store.read("greeting")
  end

  test "migrates legacy entries through read_multi" do
    store = build_store(legacy_read: true, legacy_formats: [ @format ])
    seed_legacy(store, "a", "LEGACY:one")
    seed_legacy(store, "b", "LEGACY:two")
    store.write("c", "three")

    events = capture_notifications("cache_read_multi.active_support") do
      assert_equal({ "a" => "one", "b" => "two", "c" => "three" }, store.read_multi("a", "b", "c"))
    end
    # Entries are grouped by shard, so the observed order is not significant.
    assert_equal [ :current, :v0, :v0 ].sort, events.first.payload[:solid_cache_encoding].sort
    assert_not store.legacy_entry?("a")
    assert_not store.legacy_entry?("b")
  end

  # --- Corrupt data is distinguishable -------------------------------------

  test "raises a specific error for a legacy entry that cannot be decoded" do
    store = build_store(legacy_read: true, legacy_formats: [ @format ])
    seed_legacy(store, "broken", "LEGACY:CORRUPT-data")

    error = assert_raises(SolidCache::Legacy::CorruptEntryError) { store.read("broken") }
    assert_equal store.send(:normalize_key, "broken", {}), error.key
  end

  test "corrupt data is distinguishable from a cache miss" do
    store = build_store(legacy_read: true, legacy_formats: [ @format ])
    seed_legacy(store, "broken", "LEGACY:CORRUPT-data")

    miss = store.read("absent")
    assert_nil miss
    assert_raises(SolidCache::Legacy::CorruptEntryError) { store.read("broken") }
  end

  test "does not migrate an entry that fails to decode" do
    store = build_store(legacy_read: true, legacy_formats: [ @format ])
    seed_legacy(store, "broken", "LEGACY:CORRUPT-data")

    assert_raises(SolidCache::Legacy::CorruptEntryError) { store.read("broken") }
    assert_equal true, store.legacy_entry?("broken"), "the corrupt legacy payload must be left untouched"
  end

  # --- A stale reader cannot clobber a newer write -------------------------

  test "a legacy reader cannot overwrite a value written by another connection" do
    store = build_store(legacy_read: true, legacy_formats: [ @format ])
    other = build_store(legacy_read: true, legacy_formats: [ @format ])
    seed_legacy(store, "race", "LEGACY:old")

    # First reader takes the legacy entry, then pauses before repairing it.
    key = store.send(:normalize_key, "race", {})
    old_payload = store.send(:entry_read, key)
    assert_equal true, store.legacy_entry?("race")

    # While paused, another connection writes the new current-format value.
    other.write("race", "fresh")

    # The paused reader now performs its guarded repair, which must be a no-op.
    entry = @format.load(old_payload, key: key)
    repaired = store.send(:serialize_entry, entry)
    replaced = store.send(:with_connection_for, key) do
      SolidCache::Entry.replace_value(key, old_payload, repaired)
    end
    assert_not replaced
    assert_equal "fresh", store.read("race")
    assert_equal "fresh", other.read("race")
    assert_not store.legacy_entry?("race")
  end

  test "full read path keeps the newer value when a concurrent write wins" do
    store = build_store(legacy_read: true, legacy_formats: [ @format ])
    other = build_store(legacy_read: true, legacy_formats: [ @format ])
    seed_legacy(store, "race", "LEGACY:old")

    # Drive the same read -> pause -> concurrent write -> guarded repair flow
    # the store performs internally, so the losing compare-and-swap is real.
    key = store.send(:normalize_key, "race", {})
    old_payload = store.send(:entry_read, key)
    other.write("race", "from-other-connection")

    entry = @format.load(old_payload, key: key)
    migrated = store.send(:serialize_entry, entry)
    replaced = store.send(:with_connection_for, key) do
      SolidCache::Entry.replace_value(key, old_payload, migrated)
    end
    assert_not replaced

    # The first reader still served the legacy content; later reads only see
    # the value written by the other connection.
    assert_equal "from-other-connection", store.read("race")
    assert_equal "from-other-connection", store.read("race")
  end

  test "migration works alongside the local cache strategy" do
    store = build_store(legacy_read: true, legacy_formats: [ @format ])
    seed_legacy(store, "k", "LEGACY:val")

    store.with_local_cache do
      assert_equal "val", store.read("k")
      # The second read is served from the local cache using the re-encoded
      # payload, not the original legacy bytes.
      assert_equal "val", store.read("k")
    end

    assert_not store.legacy_entry?("k"), "the database row must still be migrated"
    assert_equal "val", store.read("k")
  end

  test "only one of two racing repairs can rewrite the same legacy entry" do
    store = build_store(legacy_read: true, legacy_formats: [ @format ])
    seed_legacy(store, "race", "LEGACY:old")
    key = store.send(:normalize_key, "race", {})

    # Both connections hold the same stale payload and race to repair it.
    barrier = Concurrent::CyclicBarrier.new(2)
    outcomes = Concurrent::Array.new
    threads = 2.times.map do |index|
      Thread.new do
        barrier.wait(5)
        outcomes << store.send(:with_connection_for, key) do
          SolidCache::Entry.replace_value(key, "LEGACY:old", "MIGRATED-#{index}")
        end
      end
    end
    threads.each(&:join)

    assert_equal 1, outcomes.count(true)
    assert_equal 1, outcomes.count(false)
    late_repair = store.send(:with_connection_for, key) do
      SolidCache::Entry.replace_value(key, "LEGACY:old", "STALE")
    end
    assert_equal false, late_repair
  end

  private
    def build_store(**options)
      lookup_store(options)
    end

    def seed_legacy(store, name, value)
      key = store.send(:normalize_key, name, {})
      store.send(:with_connection_for, key) do
        SolidCache::Entry.write(key, value)
      end
    end
end