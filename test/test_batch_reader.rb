# frozen_string_literal: true

require 'maxmind/db/batch_reader'
require 'maxmind/db/file_reader'
require 'minitest/autorun'

class BatchReaderTest < Minitest::Test
  # CountingSource wraps the locked file and records every physical read,
  # including the source generation it came from.
  class CountingSource
    attr_reader :calls

    def initialize(locked)
      @locked = locked
      @calls = []
    end

    def read_range(offset, size)
      @calls << { offset: offset, size: size, source: nil }
      data, source = @locked.read_range(offset, size)
      @calls.last[:source] = source
      [data, source]
    end
  end

  # ScriptedSource is a stand-in for a locked file. Each physical read follows
  # a script, which lets a test change the file generation between reads and
  # make one read fail while another handle holds extra bytes.
  class ScriptedSource
    attr_reader :calls

    def initialize
      @calls = []
      @script = []
    end

    def on_read(offset, size, data: nil, source: source_for(0),
                error: nil, observed_size: nil)
      if error
        unless error.is_a?(Exception)
          built = MaxMind::DB::InvalidDatabaseError.new(
            'The MaxMind DB file contains bad data'
          )
          built.observed_size = observed_size || 0
          error = built
        end
      end
      @script << { offset: offset, size: size, data: data, source: source,
                   error: error }
      self
    end

    def source_for(generation, size: 64, mtime_nsec: 1_000 + generation,
                   identity: 'locked-file')
      MaxMind::DB::ReadSource.new(
        generation: generation,
        size: size,
        mtime_nsec: mtime_nsec,
        identity: identity,
      )
    end

    def read_range(offset, size)
      step = @script[@calls.length]
      @calls << { offset: offset, size: size }
      raise 'unexpected physical read in ScriptedSource' if step.nil?
      raise 'physical read ranges did not match the script' unless
        step[:offset] == offset && step[:size] == size

      raise step[:error] if step[:error]

      [step[:data], step[:source]]
    end
  end

  # OtherHandle is a separately opened file that happens to contain more bytes.
  # A correct reader must never call it to fill a range missing from the locked
  # file.
  class OtherHandle
    attr_reader :calls

    def initialize(data)
      @data = data
      @calls = []
    end

    def read_range(offset, size)
      @calls << { offset: offset, size: size }
      [@data.byteslice(offset, size), nil]
    end
  end

  def test_overlapping_requests_share_one_physical_read
    source = ScriptedSource.new
    source.on_read(2, 8, data: '23456789'.b, source: source.source_for(0))
    reader = MaxMind::DB::BatchReader.new(source, 1_024)

    results = reader.read_many([[2, 4], [4, 6]])

    assert_equal(1, source.calls.length)
    assert_equal({ offset: 2, size: 8 }, source.calls.first)
    assert_equal(['2345'.b, '456789'.b], results.map(&:data))
    assert(results.all?(&:success?))
    assert_equal([2...6, 4...10], results.map(&:range))
    assert_equal(source.source_for(0).generation, results[0].source.generation)
  end

  def test_results_keep_the_request_order_and_report_shared_ranges
    source = ScriptedSource.new
    first_source = source.source_for(0)
    second_source = source.source_for(0, mtime_nsec: 2_000)
    source.on_read(0, 6, data: 'abcdef'.b, source: first_source)
    source.on_read(40, 2, data: 'YZ'.b, source: second_source)
    reader = MaxMind::DB::BatchReader.new(source, 1_024, max_gap: 4)

    results = reader.read_many([[40, 2], [0, 3], [2, 4]])

    assert_equal(2, source.calls.length)
    assert_equal([40...42, 0...3, 2...6], results.map(&:range))
    assert_equal(['YZ'.b, 'abc'.b, 'cdef'.b], results.map(&:data))
    assert_equal(results[1].source, results[2].source)
    refute_equal(results[0].source, results[1].source)
    assert_equal(2_000, results[0].source.mtime_nsec)
  end

  def test_request_past_end_fails_alone_with_observed_length
    source = ScriptedSource.new
    source.on_read(0, 4, data: 'abcd'.b, source: source.source_for(0, size: 8))
    source.on_read(8, 2, error: 'bad data', observed_size: 0)
    reader = MaxMind::DB::BatchReader.new(source, 8, max_gap: 0)

    results = reader.read_many([[0, 4], [8, 2]])

    assert_equal('abcd'.b, results[0].data)
    assert(results[0].success?)
    assert(results[1].failure?)
    assert_equal(8...10, results[1].range)
    assert_nil(results[1].data)
    assert_equal(0, results[1].observed_size)
    assert_kind_of(MaxMind::DB::InvalidDatabaseError, results[1].error)
  end

  def test_short_merged_read_reports_the_bytes_observed_for_each_request
    source = ScriptedSource.new
    source.on_read(6, 6, error: 'bad data', observed_size: 3)
    reader = MaxMind::DB::BatchReader.new(source, 1_024)

    results = reader.read_many([[6, 4], [8, 4]])

    assert(results.all?(&:failure?))
    assert_equal(3, results[0].observed_size)
    assert_equal(1, results[1].observed_size)
    assert_equal([6...10, 8...12], results.map(&:range))
  end

  def test_large_gap_is_not_bridged
    source = ScriptedSource.new
    source.on_read(0, 4, data: 'abcd'.b, source: source.source_for(0))
    source.on_read(100, 4, data: 'WXYZ'.b, source: source.source_for(0))
    reader = MaxMind::DB::BatchReader.new(source, 1_024, max_gap: 16)

    results = reader.read_many([[0, 4], [100, 4]])

    assert_equal(2, source.calls.length)
    assert_equal([{ offset: 0, size: 4 }, { offset: 100, size: 4 }], source.calls)
    assert_equal(['abcd'.b, 'WXYZ'.b], results.map(&:data))
  end

  def test_gap_boundary_is_inclusive
    source = ScriptedSource.new
    source.on_read(0, 20, data: ('a' * 20).b, source: source.source_for(0))
    reader = MaxMind::DB::BatchReader.new(source, 1_024, max_gap: 0)

    reader.read_many([[0, 10], [10, 10]])

    assert_equal(1, source.calls.length)
  end

  def test_zero_length_and_duplicate_requests_keep_their_rules
    source = ScriptedSource.new
    source.on_read(2, 3, data: 'cde'.b, source: source.source_for(0))
    reader = MaxMind::DB::BatchReader.new(source, 1_024)

    results = reader.read_many([[2, 0], [2, 3], [2, 3], [99, 0]])

    assert_equal(1, source.calls.length)
    assert_equal([''.b, 'cde'.b, 'cde'.b, ''.b], results.map(&:data))
    assert(results.all?(&:success?))
    assert_nil(results[0].source)
    assert_nil(results[3].source)
    assert_equal(99...99, results[3].range)
  end

  def test_generation_change_is_attributed_per_physical_read
    source = ScriptedSource.new
    source.on_read(0, 4,
                   data: 'abcd'.b,
                   source: source.source_for(0, identity: 'geo.mmdb'))
    source.on_read(40, 2,
                   data: 'YZ'.b,
                   source: source.source_for(1, identity: 'geo.mmdb'))
    reader = MaxMind::DB::BatchReader.new(source, 1_024, max_gap: 0)

    results = reader.read_many([[0, 4], [40, 2]])

    assert_equal(0, results[0].source.generation)
    assert_equal(1, results[1].source.generation)
    assert_equal('geo.mmdb', results[1].source.identity)
    refute_equal(results[0].source, results[1].source)
    assert_match(/generation 1/, results[1].source.to_s)
  end

  def test_other_open_handle_cannot_supply_missing_bytes
    locked = ScriptedSource.new
    locked.on_read(0, 8, error: 'bad data', observed_size: 7)
    other = OtherHandle.new('abcdefghij'.b)
    reader = MaxMind::DB::BatchReader.new(locked, 8)

    results = reader.read_many([[0, 8]])

    assert(results.first.failure?)
    assert_equal(7, results.first.observed_size)
    assert_equal(0, other.calls.length)
  end

  def test_request_crossing_end_does_not_poison_a_later_valid_request
    path = make_tempfile('maxmind-poison', (0...32).map(&:chr).join.b)
    reader = MaxMind::DB::FileReader.new(path)
    begin
      # The crossing request sorts last and must remain its own failure while
      # the earlier, in-range requests keep their accurate shared slices.
      results = reader.read_many([[0, 4], [2, 4], [30, 3]])

      assert(results[0].success?)
      assert(results[1].success?)
      assert(results[2].failure?)
      assert_equal(2, results[2].observed_size)
      assert_equal(30...33, results[2].range)
    ensure
      reader.close
      File.delete(path)
    end
  end

  def test_group_with_only_beyond_eof_requests_issues_no_read
    source = ScriptedSource.new
    reader = MaxMind::DB::BatchReader.new(source, 8, max_gap: 0)

    results = reader.read_many([[8, 2], [20, 4]])

    assert_equal(0, source.calls.length)
    assert(results.all?(&:failure?))
    assert_equal([0, 0], results.map(&:observed_size))
    assert_equal([8...10, 20...24], results.map(&:range))
  end

  def test_invalid_arguments
    source = ScriptedSource.new

    assert_raises(ArgumentError) { MaxMind::DB::BatchReader.new(source, 1_024, max_gap: -1) }
    assert_raises(ArgumentError) { MaxMind::DB::BatchReader.new(source, 1_024).read_many([[-1, 2]]) }
    assert_raises(ArgumentError) { MaxMind::DB::BatchReader.new(source, 1_024).read_many([[0, -2]]) }
    assert_equal([], MaxMind::DB::BatchReader.new(source, 1_024).read_many([]))
    assert_raises(ArgumentError) { MaxMind::DB::BatchReader.new(source, -1) }
  end

  def test_file_reader_coalesces_with_a_counting_locked_file
    path = make_tempfile('maxmind-batch', (0...32).map(&:chr).join.b)
    reader = MaxMind::DB::FileReader.new(path)
    begin
      locked = reader.instance_variable_get(:@locked)
      counting = CountingSource.new(locked)
      batch = MaxMind::DB::BatchReader.new(counting, reader.size, max_gap: 0)

      results = batch.read_many([[2, 4], [4, 6], [29, 4], [20, 0]])

      assert_equal(2, counting.calls.length)
      assert_equal([2, 29], counting.calls.map { |call| call[:offset] })
      assert_equal([8, 3], counting.calls.map { |call| call[:size] })
      assert_equal([2...6, 4...10, 29...33, 20...20], results.map(&:range))
      assert_equal("\x02\x03\x04\x05".b, results[0].data)
      assert(results[0].success?)
      assert(results[1].success?)
      assert(results[2].failure?)
      assert_equal(3, results[2].observed_size)
      assert_equal(''.b, results[3].data)
      assert_equal(path, results[0].source.identity)
    ensure
      reader.close
      File.delete(path)
    end
  end

  def test_file_reader_read_many_detects_a_replaced_generation
    path = make_tempfile('maxmind-generation', 'a' * 40)
    reader = MaxMind::DB::FileReader.new(path)
    begin
      before = reader.read_many([[0, 2]])
      assert_equal(0, before.first.source.generation)

      File.write(path, 'b' * 80)

      after = reader.read_many([[0, 2]], max_gap: 0)
      assert_equal(1, after.first.source.generation)
      assert_equal(80, after.first.source.size)
      assert_equal('bb'.b, after.first.data)
    ensure
      reader.close
      File.delete(path)
    end
  end

  def test_single_read_keeps_the_original_error_type
    path = make_tempfile('maxmind-single', 'abcdefgh')
    reader = MaxMind::DB::FileReader.new(path)
    begin
      assert_equal('bc', reader.read(1, 2))
      assert_raises(MaxMind::DB::InvalidDatabaseError) { reader.read(8, 1) }
      assert_raises(MaxMind::DB::InvalidDatabaseError) { reader.read(7, 2) }
      assert_equal(''.b, reader.read(99, 0))
    ensure
      reader.close
      File.delete(path)
    end
  end

  private

  def build_error(observed_size)
    error = MaxMind::DB::InvalidDatabaseError.new(
      'The MaxMind DB file contains bad data'
    )
    error.observed_size = observed_size
    error
  end

  def make_tempfile(prefix, content)
    path = File.join(Dir.tmpdir, "#{prefix}-#{Process.pid}-#{object_id}.bin")
    File.binwrite(path, content)
    path
  end
end
