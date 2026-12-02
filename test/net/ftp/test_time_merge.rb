# frozen_string_literal: true

require "net/ftp"
require "test/unit"

class TimeMergeTest < Test::Unit::TestCase
  MLST_TIME = "20261203123439.800"
  MDTM_SAME_SECOND = "20261203123439"
  MDTM_NEXT_SECOND = "20261203123440"
  PRECISE_TIME = Time.utc(2026, 12, 3, 12, 34, 39, 800_000)

  def test_mlst_fact_keeps_wire_precision_and_identity
    fact = Net::FTP::TimeFact.from_mlst(MLST_TIME, identity: "generation-1")

    assert_equal(PRECISE_TIME, fact.time)
    assert_equal(Rational(1, 1_000), fact.precision)
    assert_equal(3, fact.precision_digits)
    assert_equal(:mlst, fact.source)
    assert_equal("MLST", fact.command)
    assert_equal("generation-1", fact.identity)
    assert_equal(true, fact.identity_confirmed?)
    assert_equal(PRECISE_TIME, fact.interval.lower)
    assert_equal(PRECISE_TIME + Rational(1, 1_000), fact.interval.upper)
  end

  def test_mdtm_fact_uses_one_second_interval
    fact = Net::FTP::TimeFact.from_mdtm(MDTM_SAME_SECOND)
    second = Time.utc(2026, 12, 3, 12, 34, 39)

    assert_equal(second, fact.time)
    assert_equal(Rational(1), fact.precision)
    assert_equal(:mdtm, fact.source)
    assert_equal("MDTM", fact.command)
    assert_equal(second, fact.interval.lower)
    assert_equal(second + 1, fact.interval.upper)
  end

  def test_fact_and_range_accept_keyword_construction
    fact = Net::FTP::TimeFact.new(
      time: PRECISE_TIME,
      source: :mlst,
      precision: Rational(1, 1_000),
      identity: "generation-1"
    )
    range = Net::FTP::TimeRange.new(
      start: PRECISE_TIME,
      end: PRECISE_TIME + Rational(1, 1_000)
    )

    assert_equal(fact.interval, range)
    assert_equal(PRECISE_TIME, fact.time)
    assert_equal(Rational(1, 1_000), fact.precision)
  end

  def test_merge_is_order_independent_and_keeps_precise_time
    mlst = Net::FTP::TimeFact.from_mlst(MLST_TIME, identity: "generation-1")
    mdtm = Net::FTP::TimeFact.from_mdtm(MDTM_SAME_SECOND)

    forward = mlst.merge(mdtm)
    reverse = mdtm.merge(mlst)

    assert_equal(forward, reverse)
    assert_equal(:same, forward.status)
    assert_equal(false, forward.conflict?)
    assert_equal(PRECISE_TIME, forward.time)
    assert_equal(Rational(1, 1_000), forward.precision)
    assert_equal(:mlst, forward.source)
    assert_equal([:mlst, :mdtm], forward.sources)
    assert_equal(false, forward.identity_confirmed?)
  end

  def test_next_whole_second_is_a_conflict_not_last_writer_wins
    mlst = Net::FTP::TimeFact.from_mlst(MLST_TIME, identity: "generation-1")
    mdtm = Net::FTP::TimeFact.from_mdtm(MDTM_NEXT_SECOND)

    [mlst.merge(mdtm), mdtm.merge(mlst)].each do |result|
      assert_equal(:conflict, result.status)
      assert_equal(true, result.conflict?)
      assert_nil(result.time)
      assert_nil(result.precision)
      assert_match(/intervals do not intersect/, result.reason)
      assert_equal(PRECISE_TIME, result.candidate_fact.time)
    end
  end

  def test_different_identity_is_generation_change_even_with_same_time
    first = Net::FTP::TimeFact.from_mlst(MLST_TIME, identity: "generation-1")
    second = Net::FTP::TimeFact.from_mlst(MLST_TIME, identity: "generation-2")

    result = first.merge(second)

    assert_equal(:generation_changed, result.status)
    assert_equal(true, result.generation_changed?)
    assert_equal(true, result.conflict?)
    assert_nil(result.time)
    assert_equal("object identity changed", result.reason)
  end

  def test_identity_is_confirmed_only_by_repeated_identity_evidence
    first = Net::FTP::TimeFact.from_mlst(MLST_TIME, identity: "generation-1")
    second = Net::FTP::TimeFact.from_mlst(MLST_TIME, identity: "generation-1")
    mdtm = Net::FTP::TimeFact.from_mdtm(MDTM_SAME_SECOND)

    assert_equal(true, first.merge(second).identity_confirmed?)
    assert_equal(false, first.merge(mdtm).identity_confirmed?)
  end

  def test_time_ranges_only_intersect_when_bounds_actually_overlap
    first = Net::FTP::TimeRange.new(PRECISE_TIME, PRECISE_TIME + Rational(1, 1_000))
    same = Net::FTP::TimeRange.new(
      PRECISE_TIME - Rational(1, 1_000),
      PRECISE_TIME + Rational(1, 1_000)
    )
    next_one = Net::FTP::TimeRange.new(
      PRECISE_TIME + 1,
      PRECISE_TIME + 2
    )

    assert_equal(true, first.intersects?(same))
    assert_equal(false, first.intersects?(next_one))
    assert_nil(first.intersection(next_one))
  end

  def test_mlsx_parser_keeps_precision_metadata
    ftp = Net::FTP.new
    entry = ftp.send(
      :parse_mlsx_entry,
      "Type=file;Modify=#{MLST_TIME};Unique=generation-1; /archive/file\n"
    )
    fact = entry.modify_fact

    assert_equal(PRECISE_TIME, fact.time)
    assert_equal(Rational(1, 1_000), fact.precision)
    assert_equal("generation-1", fact.identity)
    assert_equal("/archive/file", fact.pathname)
  end

  def test_entry_merge_accepts_supplementary_mdtm_in_either_position
    ftp = Net::FTP.new
    entry = ftp.send(
      :parse_mlsx_entry,
      "Type=file;Modify=#{MLST_TIME};Unique=generation-1; /archive/file\n"
    )
    mdtm = Net::FTP::TimeFact.from_mdtm(MDTM_SAME_SECOND)

    from_entry = entry.merge(mdtm)
    from_fact = mdtm.merge(entry)

    assert_equal(from_entry, from_fact)
    assert_equal(PRECISE_TIME, from_entry.time)
    assert_equal(Rational(1, 1_000), from_entry.precision)
    assert_equal(:mlst, from_entry.source)
  end

  def test_standalone_mtime_still_returns_time
    ftp = Class.new(Net::FTP) do
      def mdtm(_filename)
        MDTM_SAME_SECOND
      end
    end.new

    assert_instance_of(Time, ftp.mtime("archive/file"))
    assert_instance_of(Net::FTP::TimeFact, ftp.mdtm_fact("archive/file"))
  end

  def test_mtime_reuses_precise_mlst_fact_for_same_path
    ftp = Net::FTP.new
    ftp.define_singleton_method(:sendcmd) do |*_args|
      "250 ready\r\n type=file;modify=#{MLST_TIME};unique=I; a\r\n250 done\r\n"
    end
    ftp.define_singleton_method(:mdtm) { |_filename| MDTM_SAME_SECOND }

    mlst_time = ftp.mlst("a").modify
    mdtm_time = ftp.mtime("a")

    assert_equal(800_000_000, mlst_time.nsec)
    assert_equal(800_000_000, mdtm_time.nsec)
    assert_instance_of(Time, mdtm_time)
  end

  def test_mtime_does_not_reuse_precise_fact_when_mdtm_conflicts
    ftp = Net::FTP.new
    ftp.define_singleton_method(:sendcmd) do |*_args|
      "250 ready\r\n type=file;modify=#{MLST_TIME};unique=I; a\r\n250 done\r\n"
    end
    ftp.define_singleton_method(:mdtm) { |_filename| MDTM_NEXT_SECOND }

    ftp.mlst("a")
    time = ftp.mtime("a")

    assert_equal(Time.utc(2026, 12, 3, 12, 34, 40), time)
    assert_equal(0, time.nsec)
  end

  def test_new_mlst_generation_replaces_cached_precise_fact
    ftp = Net::FTP.new
    response = "250 ready\r\n type=file;modify=#{MLST_TIME};unique=I; a\r\n250 done\r\n"
    mdtm_value = MDTM_SAME_SECOND
    ftp.define_singleton_method(:sendcmd) { |*_args| response }
    ftp.define_singleton_method(:mdtm) { |_filename| mdtm_value }

    ftp.mlst("a")
    response = "250 ready\r\n type=file;modify=#{MDTM_NEXT_SECOND}.900;unique=J; a\r\n250 done\r\n"
    mdtm_value = MDTM_NEXT_SECOND
    replacement_time = ftp.mlst("a").modify
    mdtm_time = ftp.mtime("a")

    assert_equal(900_000_000, replacement_time.nsec)
    assert_equal(900_000_000, mdtm_time.nsec)
  end

  def test_mirror_plan_distinguishes_verified_replacement_and_unsupported
    previous = Net::FTP::TimeFact.from_mlst(MLST_TIME, identity: "generation-1")
    confirmed = Net::FTP::TimeFact.from_mlst(MLST_TIME, identity: "generation-1")
    mdtm = Net::FTP::TimeFact.from_mdtm(MDTM_SAME_SECOND)
    replacement = Net::FTP::TimeFact.from_mlst(MLST_TIME, identity: "generation-2")

    assert_equal(:skip, Net::FTP::MirrorDecision.new(
      previous: previous, current: confirmed
    ).decision)
    assert_equal(:verify, Net::FTP::MirrorDecision.new(
      previous: previous, current: mdtm
    ).decision)
    assert_equal(:replace, Net::FTP::MirrorDecision.new(
      previous: previous, current: replacement
    ).decision)
    assert_equal(:unsupported, Net::FTP::MirrorDecision.new(
      previous: previous, current: mdtm, command_supported: false
    ).decision)
    error = Net::FTPPermError.new("500 MDTM not implemented")
    assert_equal(:unsupported, Net::FTP::MirrorDecision.new(
      previous: previous, current: nil, error: error
    ).decision)
  end
end
