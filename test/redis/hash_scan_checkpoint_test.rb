# frozen_string_literal: true

$LOAD_PATH.unshift(File.expand_path("../../lib", __dir__))

require "minitest/autorun"
require "redis"
require_relative "../support/redis_mock"

# Fixed-reply coverage for the resumable HSCAN checkpoint. These tests drive a
# scripted RedisMock server (no live Redis required) and model a process exit by
# serializing the checkpoint and restoring it into a brand-new client/scanner.
class TestHashScanCheckpoint < Minitest::Test
  PROTOCOL = Integer(ENV["PROTOCOL"] || "3")

  PAGES = {
    "0" => ["1", %w[a va b vb]],
    "1" => ["2", []],
    "2" => ["0", %w[c vc]]
  }.freeze

  def new_client(port)
    Redis.new(host: "127.0.0.1", port: port, protocol: PROTOCOL, timeout: 2)
  end

  # Runs the scripted HSCAN pages and records every cursor requested.
  def with_scripted_hscan(pages = PAGES, calls = nil, &block)
    calls ||= []
    commands = {
      hscan: lambda do |key, cursor, *_args|
        calls << cursor.to_s
        pages.fetch(cursor.to_s)
      end
    }
    RedisMock.start(commands) do |port|
      block.call(port, calls)
    end
  end

  def test_canonical_resume_from_first_unconfirmed_entry
    calls = []
    with_scripted_hscan(PAGES, calls) do |port, logged|
      # First process: the first page yields a and b; only a is delivered and
      # confirmed before the job stops.
      first_redis = new_client(port)
      checkpoint = first_redis.hscan_checkpoint("hash")
      scanner = first_redis.hscan_resumable("hash", checkpoint)

      assert_equal %w[a va], scanner.next_entry
      checkpoint.confirm!
      assert_equal 1, checkpoint.confirmed
      assert_equal "a", checkpoint.last_confirmed_field
      saved = checkpoint.to_json
      first_redis.close

      # Second process / reconnect: restore the local confirmed position into a
      # fresh client. Continuation must start at b, traverse the empty non-zero
      # cursor page without stopping, and finish with c.
      second_redis = new_client(port)
      restored = Redis::HashScan::Checkpoint.from_json(saved)
      resumed = second_redis.hscan_resumable("hash", restored)

      delivered = []
      while (entry = resumed.next_entry)
        delivered << entry
        restored.confirm!
      end

      assert_equal [%w[b vb], %w[c vc]], delivered
      assert_predicate restored, :complete?
      second_redis.close
    end

    # The saved page tail (b) is served locally, so the resumed process only
    # requests the cursor chain after page 0: 1 (empty) then 2 (c, end).
    assert_equal %w[0 1 2], calls
  end

  def test_empty_page_with_nonzero_cursor_is_not_completion
    pages = {
      "0" => ["7", []],
      "7" => ["8", []],
      "8" => ["0", %w[z vz]]
    }
    calls = []
    with_scripted_hscan(pages, calls) do |port, _logged|
      redis = new_client(port)
      checkpoint = Redis::HashScan::Checkpoint.new("hash")
      scanner = Redis::HashScan::Scanner.new(redis, checkpoint)

      assert_equal [%w[z vz]], scanner.to_a
      assert_predicate checkpoint, :complete?
      redis.close
    end
    assert_equal %w[0 7 8], calls
  end

  def test_iterator_next_advances_position_and_ends_with_stop_iteration
    calls = []
    with_scripted_hscan(PAGES, calls) do |port, _logged|
      redis = new_client(port)
      checkpoint = redis.hscan_checkpoint("hash")
      scanner = Redis::HashScan::Scanner.new(redis, checkpoint)

      assert_equal %w[a va], scanner.next
      assert_equal 1, checkpoint.confirmed
      saved = checkpoint.to_json
      redis.close

      restarted_redis = new_client(port)
      restored = Redis::HscanCheckpoint.from_json(saved)
      restarted_scanner = Redis::HscanScanner.new(restarted_redis, restored)

      assert_equal %w[b vb], restarted_scanner.next
      assert_equal %w[c vc], restarted_scanner.next
      assert_raises(StopIteration) { restarted_scanner.next }
      assert_predicate restored, :complete?
      restarted_redis.close
    end
  end

  def test_block_form_with_explicit_confirmation_and_early_stop
    with_scripted_hscan(PAGES) do |port, _calls|
      redis = new_client(port)
      checkpoint = Redis::HashScan::Checkpoint.new("hash")
      delivered = []

      redis.hscan_resumable("hash", checkpoint) do |field, value|
        delivered << [field, value]
        checkpoint.ack!
        break if field == "a"
      end

      assert_equal [%w[a va]], delivered
      saved = checkpoint.to_json
      redis.close

      redis2 = new_client(port)
      restored = Redis::HashScan::Checkpoint.load(saved)
      remaining = []
      redis2.hscan_resume("hash", restored) do |field, value|
        remaining << [field, value]
        restored.confirm!
      end

      assert_equal [%w[b vb], %w[c vc]], remaining
      redis2.close
    end
  end

  def test_checkpoint_serialization_preserves_options_and_position
    checkpoint = Redis::HashScan::Checkpoint.new(
      "hash", match: "key:*", count: 12, novalues: true
    )
    checkpoint.record_page!("0", "3", %w[f1 f2])
    checkpoint.confirm!

    round_tripped = Redis::HashScan::Checkpoint.from_json(checkpoint.to_json)
    assert_equal "hash", round_tripped.key
    assert_equal({ match: "key:*", count: 12, novalues: true }, round_tripped.options)
    assert_equal({ match: "key:*", count: 12, novalues: true }, round_tripped.scan_options)
    assert_equal "3", round_tripped.cursor
    assert_equal "0", round_tripped.page_cursor
    assert_equal %w[f1 f2], round_tripped.entries
    assert_equal 1, round_tripped.confirmed
    assert_equal checkpoint.digest, round_tripped.digest
    assert_equal "f2", round_tripped.current_entry
    assert_equal "f1", round_tripped.last_confirmed_field
    assert_predicate round_tripped, :restored

    hash_round_trip = Redis::HashScan::Checkpoint.from_h(checkpoint.to_h)
    assert_equal checkpoint.to_h, hash_round_trip.to_h

    Dir.mktmpdir do |dir|
      path = File.join(dir, "scan.json")
      checkpoint.save_file(path)
      loaded = Redis::HashScan::Checkpoint.load_file(path)
      assert_equal checkpoint.to_h, loaded.to_h

      path2 = File.join(dir, "scan2.json")
      checkpoint.save(path2)
      assert_equal checkpoint.to_h, Redis::HashScan::Checkpoint.load(path2).to_h
      File.write(File.join(dir, "scan3.json"), checkpoint)
      assert_equal checkpoint.to_h,
                   Redis::HashScan::Checkpoint.load(File.join(dir, "scan3.json")).to_h
      assert_equal checkpoint.to_json, checkpoint.to_s
      assert_equal checkpoint.to_h, Redis::HashScan::Checkpoint.parse(checkpoint.to_json).to_h
    end
  end

  def test_match_and_count_options_are_sent_to_hscan
    seen_args = []
    commands = {
      hscan: lambda do |key, cursor, *args|
        seen_args << [key, cursor.to_s, args]
        ["0", []]
      end
    }
    RedisMock.start(commands) do |port|
      redis = new_client(port)
      checkpoint = Redis::HashScan::Checkpoint.new("hash", match: "field:*", count: 7)
      scanner = Redis::HashScan::Scanner.new(redis, checkpoint)
      assert_empty scanner.to_a
      redis.close
    end

    key, cursor, args = seen_args.first
    assert_equal "hash", key
    assert_equal "0", cursor
    assert_includes args, "MATCH"
    assert_includes args, "field:*"
    assert_includes args, "COUNT"
    assert_includes args, "7"
  end

  def test_novalues_mode_resumes_field_strings
    pages = { "0" => ["1", %w[a b]], "1" => ["0", %w[c]] }
    with_scripted_hscan(pages) do |port, _calls|
      redis = new_client(port)
      checkpoint = redis.hscan_checkpoint("hash", novalues: true)
      scanner = Redis::HashScan::Scanner.new(redis, checkpoint)

      assert_equal %w[a b c], scanner.to_a
      redis.close
    end
  end

  def test_strict_verification_passes_when_fixed_replies_reproduce_page
    calls = []
    with_scripted_hscan(PAGES, calls) do |port, logged|
      redis = new_client(port)
      checkpoint = Redis::HashScan::Checkpoint.new("hash")
      scanner = Redis::HashScan::Scanner.new(redis, checkpoint)
      assert_equal %w[a va], scanner.next_entry
      checkpoint.confirm!
      saved = checkpoint.to_json
      redis.close

      redis2 = new_client(port)
      restored = Redis::HashScan::Checkpoint.from_json(saved)
      resumed = Redis::HashScan::Scanner.new(redis2, restored, verify: true)

      assert_equal %w[b vb], resumed.next_entry
      report = resumed.verification
      assert report.verified?, "expected fixed reply to reproduce the page: #{report.inspect}"
      assert_equal :match, report.reason
      restored.confirm!
      rest = []
      while (entry = resumed.next_entry)
        rest << entry
        restored.confirm!
      end
      assert_equal [%w[c vc]], rest
      redis2.close
    end
    # run1 request 0; the lazy resume check re-requests 0; then cursors 1 and 2.
    assert_equal %w[0 0 1 2], calls
  end

  def test_verify_page_reports_mismatch_when_reconnected_page_differs
    zero_requests = 0
    commands = {
      hscan: lambda do |key, cursor, *_args|
        if cursor.to_s == "0"
          zero_requests += 1
          # The first request is the original page; the re-check after
          # "reconnect" gets a different page for the same cursor.
          return ["1", %w[a va b vb]] if zero_requests == 1
          return ["9", %w[x vx y vy]]
        end
        case cursor.to_s
        when "1" then ["2", []]
        when "2" then ["0", %w[c vc]]
        end
      end
    }

    RedisMock.start(commands) do |port|
      first = new_client(port)
      checkpoint = first.hscan_checkpoint("hash")
      scanner = Redis::HashScan::Scanner.new(first, checkpoint)
      assert_equal %w[a va], scanner.next_entry
      checkpoint.confirm!
      saved = checkpoint.to_json
      first.close

      reconnected = new_client(port)
      restored = Redis::HashScan::Checkpoint.from_json(saved)
      resumed = Redis::HashScan::Scanner.new(reconnected, restored)

      report = resumed.verify_page
      refute report.verified?
      assert_equal :page_changed, report.reason
      assert_equal "0", report.cursor
      assert_equal restored.digest, report.expected_digest
      refute_equal report.expected_digest, report.actual_digest
      reconnected.close
    end
  end

  def test_strict_resume_raises_page_identity_error_instead_of_faking_recovery
    zero_requests = 0
    commands = {
      hscan: lambda do |key, cursor, *_args|
        if cursor.to_s == "0"
          zero_requests += 1
          return ["1", %w[a va b vb]] if zero_requests == 1
          # After reconnect the same cursor cannot be proven to address the
          # original [a, b] page: the fixed reply now carries unrelated entries.
          return ["9", %w[x vx y vy]]
        end
        case cursor.to_s
        when "1" then ["2", []]
        when "2" then ["0", %w[c vc]]
        end
      end
    }

    RedisMock.start(commands) do |port|
      first = new_client(port)
      checkpoint = first.hscan_checkpoint("hash")
      scanner = Redis::HashScan::Scanner.new(first, checkpoint)
      assert_equal %w[a va], scanner.next_entry
      checkpoint.confirm!
      saved = checkpoint.to_json
      first.close

      reconnected = new_client(port)
      restored = Redis::HashScan::Checkpoint.from_json(saved)
      resumed = Redis::HashScan::Scanner.new(reconnected, restored, verify: true)

      error = assert_raises(Redis::HashScan::PageIdentityError) { resumed.next_entry }
      assert_equal "hash", error.key
      assert_equal "0", error.cursor
      assert_equal :page_changed, error.reason
      refute error.report.verified?

      # The mismatched page must never be delivered through the enumerator.
      assert_raises(Redis::HashScan::PageIdentityError) { resumed.to_a }
      reconnected.close
    end
  end

  def test_verify_page_without_recorded_page_reports_no_page
    with_scripted_hscan(PAGES) do |port, _calls|
      redis = new_client(port)
      scanner = Redis::HashScan::Scanner.new(redis, Redis::HashScan::Checkpoint.new("hash"))
      report = scanner.verify_page
      refute report.verified?
      assert_equal :no_recorded_page, report.reason
      redis.close
    end
  end

  def test_default_mode_acknowledges_best_effort_duplicates_and_omissions
    with_scripted_hscan(PAGES) do |port, _calls|
      redis = new_client(port)
      scanner = Redis::HashScan::Scanner.new(
        redis, Redis::HashScan::Checkpoint.new("hash")
      )
      guarantee = scanner.guarantee
      assert_equal false, guarantee[:stable_pages]
      assert_equal false, guarantee[:snapshot]
      assert_includes guarantee[:notice], "Duplicates and omissions are possible"
      assert_equal [%w[a va], %w[b vb], %w[c vc]], scanner.to_a
      redis.close
    end
  end

  def test_two_batches_keep_independent_positions_and_scan_each_fully
    calls = []
    with_scripted_hscan(PAGES, calls) do |port, logged|
      redis = new_client(port)
      batch_one = Redis::HashScan::Checkpoint.new("hash")
      batch_two = Redis::HashScan::Checkpoint.new("hash")

      scanner_one = Redis::HashScan::Scanner.new(redis, batch_one)
      assert_equal [%w[a va], %w[b vb], %w[c vc]], scanner_one.to_a

      # A second batch over the same key has its own position and walks the
      # cursor chain from 0 again; no shared state clips or advances it.
      scanner_two = Redis::HashScan::Reader.new(redis, batch_two)
      assert_equal [%w[a va], %w[b vb], %w[c vc]], scanner_two.to_a
      assert_predicate batch_one, :complete?
      assert_predicate batch_two, :complete?

      redis.close
    end
    assert_equal %w[0 1 2 0 1 2], calls
  end

  def test_legacy_hscan_each_output_and_enumerator_are_unchanged
    calls = []
    with_scripted_hscan(PAGES, calls) do |port, _logged|
      redis = new_client(port)
      enumerator = redis.hscan_each("hash")
      assert_instance_of Enumerator, enumerator

      collected = []
      redis.hscan_each("hash") { |field, value| collected << [field, value] }
      assert_equal [%w[a va], %w[b vb], %w[c vc]], collected
      assert_equal [%w[a va], %w[b vb], %w[c vc]], redis.hscan_each("hash").to_a
      redis.close
    end
    assert_equal %w[0 1 2 0 1 2], calls
  end

  def test_client_facade_aliases_and_constants
    redis = Redis.new(host: "127.0.0.1", port: 1, timeout: 0.1)
    begin
      checkpoint = redis.hscan_checkpoint("h", count: 3)
      assert_instance_of Redis::HashScan::Checkpoint, checkpoint
      positioned = redis.hscan_position("h", count: 3)
      assert_instance_of Redis::HashScan::Checkpoint, positioned
      assert_equal({ count: 3 }, positioned.scan_options)
      assert_equal Redis::HashScan::Checkpoint, Redis::HscanCheckpoint
      assert_equal Redis::HashScan::Checkpoint, Redis::HscanPosition
      assert_equal Redis::HashScan::Scanner, Redis::HscanScanner
      assert_equal Redis::HashScan::Scanner, Redis::HscanReader
      assert_equal Redis::HashScan::PageIdentityError, Redis::HscanPageIdentityError
      assert_respond_to redis, :hscan_resumable
      assert_respond_to redis, :hscan_resume
    ensure
      redis.close
    end
  end

  def test_position_accessor_and_confirmation_aliases
    checkpoint = Redis::HashScan::Checkpoint.new("hash")
    checkpoint.record_page!("0", "1", [%w[a va], %w[b vb]])

    assert_equal 0, checkpoint.offset
    assert_equal 0, checkpoint.index
    checkpoint.confirm
    assert_equal 1, checkpoint.confirmed
    assert_equal 1, checkpoint.offset
    assert_equal %w[b vb], checkpoint.current_entry
    checkpoint.ack
    assert_equal 2, checkpoint.index
    assert_nil checkpoint.current_entry

    checkpoint.index = 0
    assert_equal 0, checkpoint.confirmed
    assert_equal %w[a va], checkpoint.current_entry
    assert_equal Redis::HashScan::PageIdentityError, Redis::HashScan::PageMismatchError
    assert_equal Redis::HashScan::PageIdentityError, Redis::HscanPageMismatchError
  end

  def test_immediately_empty_hash_completes_without_items
    pages = { "0" => ["0", []] }
    with_scripted_hscan(pages) do |port, calls|
      redis = new_client(port)
      checkpoint = Redis::HashScan::Checkpoint.new("empty")
      scanner = Redis::HashScan::Scanner.new(redis, checkpoint)
      assert_equal [], scanner.to_a
      assert_predicate checkpoint, :complete?
      redis.close
    end
  end

  def test_stable_and_strict_option_spellings_enable_identity_check
    zero_requests = 0
    commands = {
      hscan: lambda do |key, cursor, *_args|
        if cursor.to_s == "0"
          zero_requests += 1
          return ["1", %w[a va]] if zero_requests == 1
          return ["9", %w[x vx]]
        end
        ["0", []]
      end
    }

    RedisMock.start(commands) do |port|
      first = new_client(port)
      checkpoint = Redis::HashScan::Checkpoint.new("hash")
      scanner = Redis::HashScan::Scanner.new(first, checkpoint)
      assert_equal %w[a va], scanner.next_entry
      checkpoint.confirm!
      saved = checkpoint.to_json
      first.close

      redis = new_client(port)
      restored = Redis::HashScan::Checkpoint.from_json(saved)
      strict_scanner = redis.hscan_resumable("hash", restored, strict: true)
      assert_raises(Redis::HashScan::PageMismatchError) { strict_scanner.next_entry }
      redis.close
    end
  end
end
