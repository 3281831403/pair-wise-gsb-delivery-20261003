# frozen_string_literal: true

require "net/ftp"
require "test/unit"

class DirectoryDiffTest < Test::Unit::TestCase
  private

  # Parses locally simulated, legal MLSD response lines with the same parser
  # used by Net::FTP#mlsd, without opening any socket.
  def parse_lines(lines)
    ftp = Net::FTP.allocate
    lines.map { |line| ftp.send(:parse_mlsx_entry, line) }
  end

  def snapshot(lines, generation:, complete: true)
    Net::FTP::DirectorySnapshot.new(
      parse_lines(lines),
      generation: generation,
      complete: complete
    )
  end

  public

  def test_unique_match_reports_rename_with_paths_and_basis
    old = snapshot(
      ["Type=file;Unique=I;Size=10;Modify=20200101000000; a"],
      generation: "gen-1"
    )
    new = snapshot(
      ["Type=file;Unique=I;Size=10;Modify=20200101000000; z"],
      generation: "gen-1"
    )

    result = Net::FTP::DirectoryDiff.diff(old, new)

    assert_equal(1, result.renames.size)
    rename = result.renames.first
    assert_equal("a", rename.old_path)
    assert_equal("z", rename.new_path)
    assert_equal(:strong, rename.confidence)
    assert(rename.strong?)
    assert(!rename.weak?)
    assert(rename.confirmed?)
    assert(!rename.pending?)
    assert_match(/unique/i, rename.basis)
    assert(rename.reuse_local_copy?)
    assert(!rename.content_changed?)
    assert_equal([], result.additions)
    assert_equal([], result.deletions)
    assert_equal([], result.entries_to_download)
  end

  # First complete enumeration: a with unique I and b with unique J.
  # Second enumeration in the same generation: z with unique I, then the
  # listing fails halfway through.
  def test_partial_listing_keeps_pending_candidate_and_no_deletion
    old = snapshot(
      [
        "Type=file;Unique=I;Size=10;Modify=20200101000000; a",
        "Type=file;Unique=J;Size=20;Modify=20200101000000; b",
      ],
      generation: "gen-1"
    )
    partial_new = snapshot(
      ["Type=file;Unique=I;Size=10;Modify=20200101000000; z"],
      generation: "gen-1",
      complete: false
    )

    result = Net::FTP::DirectoryDiff.diff(old, partial_new)

    assert_equal([], result.renames)
    assert_equal(1, result.pending_renames.size)
    candidate = result.pending_renames.first
    assert_equal("a", candidate.old_path)
    assert_equal("z", candidate.new_path)
    assert(candidate.pending?)
    assert(!candidate.confirmed?)
    assert_equal(:strong, candidate.confidence)

    # b must not be treated as deleted while the listing is truncated.
    assert_equal([], result.deletions)
    assert_equal(["b"], result.unconfirmed_removals.map(&:pathname))
    assert_equal([], result.additions)

    # A later, complete read of the same generation confirms a -> z and only b
    # (which is genuinely absent now) is reported as deleted.
    complete_new = snapshot(
      ["Type=file;Unique=I;Size=10;Modify=20200101000000; z"],
      generation: "gen-1"
    )
    confirmed = Net::FTP::DirectoryDiff.diff(old, complete_new)
    assert_equal(["z"], confirmed.renames.map(&:new_path))
    assert_equal(["b"], confirmed.deletions.map(&:pathname))
    assert_equal([], confirmed.unconfirmed_removals)
  end

  def test_unique_is_not_matched_across_generations
    old = snapshot(
      ["Type=file;Unique=I;Size=10;Modify=20200101000000; a"],
      generation: "gen-1"
    )
    other_generation = snapshot(
      ["Type=file;Unique=I;Size=10;Modify=20200101000000; z"],
      generation: "gen-2"
    )

    result = Net::FTP::DirectoryDiff.diff(old, other_generation)

    assert_equal([], result.all_renames)
    assert_equal(["z"], result.additions.map(&:pathname))
    assert_equal(["a"], result.deletions.map(&:pathname))
    assert_equal(["z"], result.entries_to_download.map(&:pathname))
  end

  def test_same_unique_used_by_two_paths_is_reported_as_ambiguous
    old = snapshot(
      [
        "Type=file;Unique=I;Size=10;Modify=20200101000000; a",
        "Type=file;Unique=I;Size=10;Modify=20200101000000; b",
      ],
      generation: "gen-1"
    )
    new = snapshot(
      ["Type=file;Unique=I;Size=10;Modify=20200101000000; z"],
      generation: "gen-1"
    )

    result = Net::FTP::DirectoryDiff.diff(old, new)

    assert_equal([], result.all_renames)
    assert_equal(1, result.ambiguities.size)
    ambiguity = result.ambiguities.first
    assert_equal("I", ambiguity.unique)
    assert_equal(["a", "b"], ambiguity.old_entries.map(&:pathname))
    assert_equal(["z"], ambiguity.new_entries.map(&:pathname))
    # No one-to-one rename can be derived, and z still has to be downloaded
    # because no object could be matched to it.  The listing is complete, so
    # the unmatched old members are reported as deletions.
    assert_equal(["z"], result.additions.map(&:pathname))
    assert_equal(["a", "b"], result.deletions.map(&:pathname))
    assert_equal([], result.unconfirmed_removals)
  end

  def test_weak_rule_matches_size_and_modify_without_unique_and_is_marked
    old = snapshot(
      ["Type=file;Size=10;Modify=20200101000000; a"],
      generation: "gen-1"
    )
    new = snapshot(
      ["Type=file;Size=10;Modify=20200101000000; z"],
      generation: "gen-1"
    )

    result = Net::FTP::DirectoryDiff.diff(old, new)

    assert_equal(1, result.renames.size)
    rename = result.renames.first
    assert_equal("a", rename.old_path)
    assert_equal("z", rename.new_path)
    assert_equal(:weak, rename.confidence)
    assert(rename.weak?)
    assert(!rename.strong?)
    assert_match(/weak/i, rename.basis)
  end

  def test_weak_rule_is_not_used_when_unique_facts_conflict
    old = snapshot(
      ["Type=file;Unique=I;Size=10;Modify=20200101000000; a"],
      generation: "gen-1"
    )
    new = snapshot(
      ["Type=file;Unique=K;Size=10;Modify=20200101000000; z"],
      generation: "gen-1"
    )

    result = Net::FTP::DirectoryDiff.diff(old, new)

    assert_equal([], result.all_renames)
    assert_equal(["z"], result.additions.map(&:pathname))
    assert_equal(["a"], result.deletions.map(&:pathname))
  end

  def test_weak_rule_requires_a_one_to_one_match
    old = snapshot(
      [
        "Type=file;Size=10;Modify=20200101000000; a",
        "Type=file;Size=10;Modify=20200101000000; b",
      ],
      generation: "gen-1"
    )
    new = snapshot(
      ["Type=file;Size=10;Modify=20200101000000; z"],
      generation: "gen-1"
    )

    result = Net::FTP::DirectoryDiff.diff(old, new)

    assert_equal([], result.all_renames)
    assert_equal(["z"], result.additions.map(&:pathname))
    assert_equal(["a", "b"].sort,
                 result.deletions.map(&:pathname).sort)
  end

  def test_weak_rename_in_partial_listing_is_pending_and_not_deleted
    old = snapshot(
      [
        "Type=file;Size=10;Modify=20200101000000; a",
        "Type=file;Size=20;Modify=20200101000000; b",
      ],
      generation: "gen-1"
    )
    new = snapshot(
      ["Type=file;Size=10;Modify=20200101000000; z"],
      generation: "gen-1",
      complete: false
    )

    result = Net::FTP::DirectoryDiff.diff(old, new)

    assert_equal([], result.renames)
    candidate = result.pending_renames.first
    assert_equal("a", candidate.old_path)
    assert_equal("z", candidate.new_path)
    assert(candidate.weak?)
    assert(candidate.pending?)
    assert_equal([], result.deletions)
    assert_equal(["b"], result.unconfirmed_removals.map(&:pathname))
  end

  def test_strong_rename_with_changed_size_keeps_download_plan
    old = snapshot(
      ["Type=file;Unique=I;Size=10;Modify=20200101000000; a"],
      generation: "gen-1"
    )
    new = snapshot(
      ["Type=file;Unique=I;Size=11;Modify=20200101000000; z"],
      generation: "gen-1"
    )

    result = Net::FTP::DirectoryDiff.diff(old, new)

    rename = result.renames.first
    assert_equal("a", rename.old_path)
    assert_equal("z", rename.new_path)
    assert(rename.content_changed?)
    assert(!rename.reuse_local_copy?)
    assert_equal(["z"], result.entries_to_download.map(&:pathname))
  end

  def test_strong_rename_with_changed_modify_time_keeps_download_plan
    old = snapshot(
      ["Type=file;Unique=I;Size=10;Modify=20200101000000; a"],
      generation: "gen-1"
    )
    new = snapshot(
      ["Type=file;Unique=I;Size=10;Modify=20200102000000; z"],
      generation: "gen-1"
    )

    result = Net::FTP::DirectoryDiff.diff(old, new)

    rename = result.renames.first
    assert(rename.content_changed?)
    assert_equal(["z"], result.entries_to_download.map(&:pathname))
  end

  def test_same_path_with_changed_content_is_modified_not_renamed
    old = snapshot(
      ["Type=file;Unique=I;Size=10;Modify=20200101000000; a"],
      generation: "gen-1"
    )
    new = snapshot(
      ["Type=file;Unique=I;Size=12;Modify=20200102000000; a"],
      generation: "gen-1"
    )

    result = Net::FTP::DirectoryDiff.diff(old, new)

    assert_equal([], result.all_renames)
    assert_equal(1, result.modified.size)
    assert_equal([], result.unchanged)
    assert_equal(["a"], result.entries_to_download.map(&:pathname))
  end

  def test_unchanged_entry_needs_no_download
    old = snapshot(
      ["Type=file;Unique=I;Size=10;Modify=20200101000000; a"],
      generation: "gen-1"
    )
    new = snapshot(
      ["Type=file;Unique=I;Size=10;Modify=20200101000000; a"],
      generation: "gen-1"
    )

    result = Net::FTP::DirectoryDiff.diff(old, new)

    assert_equal([], result.all_renames)
    assert_equal(1, result.unchanged.size)
    assert_equal([], result.entries_to_download)
  end

  def test_directories_are_ignored
    old = snapshot(
      [
        "Type=cdir;Unique=D;Modify=20200101000000; .",
        "Type=pdir;Unique=P;Modify=20200101000000; ..",
        "Type=dir;Unique=S;Modify=20200101000000; sub",
        "Type=file;Unique=I;Size=10;Modify=20200101000000; a",
      ],
      generation: "gen-1"
    )
    new = snapshot(
      [
        "Type=cdir;Unique=D;Modify=20200101000000; .",
        "Type=pdir;Unique=P;Modify=20200101000000; ..",
        "Type=dir;Unique=S;Modify=20200101000000; sub",
        "Type=file;Unique=I;Size=10;Modify=20200101000000; a",
      ],
      generation: "gen-1"
    )

    result = Net::FTP::DirectoryDiff.diff(old, new)

    assert_equal([], result.all_renames)
    assert_equal([], result.deletions)
    assert_equal([], result.additions)
    assert_equal(1, result.unchanged.size)
  end

  def test_input_snapshots_are_not_modified
    old_lines = [
      "Type=file;Unique=I;Size=10;Modify=20200101000000; a",
      "Type=file;Unique=J;Size=20;Modify=20200101000000; b",
    ]
    new_lines = [
      "Type=file;Unique=I;Size=10;Modify=20200101000000; z",
    ]
    old = snapshot(old_lines, generation: "gen-1")
    new = snapshot(new_lines, generation: "gen-1", complete: false)

    Net::FTP::DirectoryDiff.diff(old, new)

    assert_equal(old_lines.size, old.entries.size)
    assert_equal(%w[a b], old.entries.map(&:pathname))
    assert_equal(%w[z], new.entries.map(&:pathname))
    assert_equal(%w[a b], old.file_entries.map(&:pathname))
    assert(!new.complete?)
  end
end
