# frozen_string_literal: true

require "net/imap"
require "test/unit"
require "tmpdir"

class TestCopyUIDLedger < Net::IMAP::TestCase
  CopyUIDData   = Net::IMAP::CopyUIDData
  CopyUIDLedger = Net::IMAP::CopyUIDLedger

  def add(ledger, era, destination, source, batch: nil)
    data = CopyUIDData.new(
      uidvalidity: era,
      source_uids: source.to_s,
      assigned_uids: destination.to_s
    )
    ledger.add(data, batch: batch)
  end

  def decisive_ledger
    ledger = CopyUIDLedger.new
    add(ledger, 10, 21, 7, batch: "batch-gen10")
    add(ledger, 11, 21, 7, batch: "batch-gen11-a")
    add(ledger, 11, 24, 7, batch: "batch-gen11-b")
    ledger
  end

  test "same target number in different generations are independent records" do
    ledger = decisive_ledger
    history = ledger.history_for(7)

    assert_equal 3, history.size
    assert_equal([[10, 21], [11, 21], [11, 24]],
                 history.map { |pair| [pair.uidvalidity, pair.target_uid] })
    assert_not_equal history[0], history[1]
    assert_not_equal history[0].receipt_id, history[1].receipt_id
    assert_equal "batch-gen10", history[0].batch
    assert_equal "batch-gen11-a", history[1].batch
    assert_equal "batch-gen11-b", history[2].batch
    assert_equal [0, 0, 0], history.map(&:position)
    assert_equal [1, 2, 3], history.map(&:sequence)
  end

  test "reverse lookup is scoped to the destination generation" do
    ledger = decisive_ledger

    era10 = ledger.reverse_for(21, uidvalidity: 10)
    assert_equal 7, era10.source_uid
    assert_equal 10, era10.uidvalidity
    assert_equal "batch-gen10", era10.batch

    era11_21 = ledger.reverse_for(21, uidvalidity: 11)
    assert_equal 7, era11_21.source_uid
    assert_equal 21, era11_21.target_uid
    assert_equal "batch-gen11-a", era11_21.batch

    era11_24 = ledger.reverse_for(24, era: 11)
    assert_equal 7, era11_24.source_uid

    assert_equal 1, ledger.by_target(21, uidvalidity: 10).size
    assert_equal 1, ledger.by_target(21, uidvalidity: 11).size
    assert_equal 3, ledger.by_source(7).size
    assert_equal 7, ledger.reverse_lookup(21, era: 10).source_uid
  end

  test "conflict is reported inside the generation while both pairs remain" do
    ledger = decisive_ledger

    conflict = ledger.conflicts_for(11)[7]
    assert_not_nil conflict
    assert_equal [21, 24], conflict.target_uids
    assert_equal 2, conflict.records.size
    assert_equal([[7, 21], [7, 24]],
                 conflict.records.map { |p| [p.source_uid, p.target_uid] })

    assert_equal({}, ledger.conflicts_for(10))
    assert_equal({ 11 => { 7 => conflict } }, ledger.conflicts)
    assert_equal 1, ledger.conflict_objects.size
    assert ledger.has_conflicts?(11)
    refute ledger.has_conflicts?(10)
    assert ledger.has_conflicts?
  end

  test "redelivering the same receipt is deduplicated without new conflicts" do
    ledger = decisive_ledger
    third = ledger.receipts.last

    assert_equal third, add(ledger, 11, 24, 7, batch: "batch-gen11-b")
    assert_equal third, ledger.add(
      CopyUIDData.new(uidvalidity: 11, source_uids: "7", assigned_uids: "24"),
      batch: "batch-gen11-b"
    )

    assert_equal 3, ledger.receipts.size
    assert_equal 2, ledger.duplicate_count
    assert_equal 3, ledger.history_for(7).size
    assert_equal [21, 24], ledger.conflicts_for(11)[7].target_uids

    add(ledger, 10, 21, 7, batch: "batch-gen10")
    add(ledger, 11, 21, 7, batch: "batch-gen11-a")
    assert_equal 3, ledger.receipts.size
    assert_equal 4, ledger.duplicate_count
    assert_equal 2, ledger.conflicts_for(11)[7].records.size
  end

  test "pairing follows the server receipt original position" do
    ledger = CopyUIDLedger.new
    ledger.add(CopyUIDData.new(uidvalidity: 5, source_uids: "7,9",
                               assigned_uids: "32,31"), batch: "ordered")

    assert_equal 32, ledger.history_for(7).first.target_uid
    assert_equal 31, ledger.history_for(9).first.target_uid

    data = CopyUIDData.new(5, "7,9", "32,31")
    assert_equal({ 7 => 32, 9 => 31 }, data.uid_mapping)
    assert_equal 32, data.assigned_uid_for(7)
    assert_equal 9, data.source_uid_for(31)
    assert_equal([[7, 32], [9, 31]], data.each_uid_pair.to_a)
  end

  test "long ranges use ordered indexes and compressed window projections" do
    ledger = CopyUIDLedger.new
    ledger.add(
      CopyUIDData.new(
        uidvalidity: 11,
        source_uids: "1:2000000",
        assigned_uids: "1000001:3000000"
      ),
      batch: "big-range"
    )

    single = ledger.history_for(1_000_000)
    assert_equal 1, single.size
    assert_equal 2_000_000, single.first.target_uid

    window = ledger.history_for(999_998..1_000_000)
    assert_equal(
      [[999_998, 1_999_998], [999_999, 1_999_999], [1_000_000, 2_000_000]],
      window.map { |p| [p.source_uid, p.target_uid] }
    )
    assert_equal "1999998:2000000",
                 ledger.target_sequence_set_for(999_998..1_000_000).to_s
    assert_equal "1000007", ledger.target_sequence_set_for(7).to_s
    assert_equal [1_000_000],
                 ledger.source_sequence_set_for_target(
                   2_000_000, uidvalidity: 11
                 ).numbers

    assert_raise(ArgumentError) do
      ledger.source_sequence_set_for_target(2_000_000)
    end
  end

  test "receipts survive a JSON offline snapshot and replay deduplicates" do
    ledger = decisive_ledger
    Dir.mktmpdir do |dir|
      path = File.join(dir, "receipts.json")
      ledger.save(path)

      reloaded = CopyUIDLedger.load(path)
      assert_equal 3, reloaded.receipts.size
      assert_equal(
        [[10, 21], [11, 21], [11, 24]],
        reloaded.history_for(7).map { |p| [p.uidvalidity, p.target_uid] }
      )
      assert_equal 7, reloaded.reverse_for(21, uidvalidity: 10).source_uid
      assert_equal [21, 24], reloaded.conflicts_for(11)[7].target_uids

      add(reloaded, 11, 24, 7, batch: "batch-gen11-b")
      assert_equal 3, reloaded.receipts.size
      assert_equal 2, reloaded.conflicts_for(11)[7].records.size

      from_json = CopyUIDLedger.from_json(ledger.to_json)
      assert_equal 3, from_json.history_for(7).size
      assert_equal 1, from_json.conflict_objects.size
    end
  end

  test "alternative constants and ingestion aliases are available" do
    assert_equal CopyUIDLedger, Net::IMAP::UidCopyLedger
    assert_equal CopyUIDLedger, Net::IMAP::CopyUIDHistory
    assert_equal CopyUIDLedger, Net::IMAP::CopyReceiptLedger
    assert_equal Net::IMAP::CopyUIDPair, Net::IMAP::CopyUIDRecord
    assert_equal Net::IMAP::CopyUIDConflict, Net::IMAP::CopyConflict

    ledger = Net::IMAP::UidCopyLedger.new
    assert_kind_of Net::IMAP::CopyUIDReceipt,
                   ledger.record(
                     CopyUIDData.new(
                       uidvalidity: 3, source_uids: 1, assigned_uids: 9
                     )
                   )
    assert_kind_of Net::IMAP::CopyUIDReceipt,
                   ledger.ingest(
                     CopyUIDData.new(
                       uidvalidity: 3, source_uids: 2, assigned_uids: 10
                     )
                   )
    assert_kind_of Net::IMAP::CopyUIDReceipt,
                   ledger << CopyUIDData.new(
                     uidvalidity: 4, source_uids: 3, assigned_uids: 11
                   )
    assert_equal 3, ledger.size
    assert_equal 3, ledger.each_pair.to_a.size
    assert_equal 3, ledger.to_a.size
  end
end
