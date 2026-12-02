# frozen_string_literal: true

require_relative 'test_helper'
require_relative 'helpers/assert_entry'

class ZipFileSplitTest < Minitest::Test
  TEST_ZIP = TestZipFile::TEST_ZIP2.clone
  TEST_ZIP.zip_name = 'large_zip_file.zip'
  TEST_ZIP_FIRST_SEGMENT = 'large_zip_file.zip.001'
  EXTRACTED_FILENAME = 'test/data/generated/extEntrySplit'
  UNSPLITTED_FILENAME = 'test/data/generated/unsplitted.zip'
  ENTRY_TO_EXTRACT = TEST_ZIP.entry_names.first
  GENERATED_DIR = 'test/data/generated'
  RESUME_ZIP = "#{GENERATED_DIR}/resume_zip_file.zip".freeze
  SEGMENT_SIZE = 65_536
  SIGNATURE = [::Zip::SPLIT_FILE_SIGNATURE].pack('V').freeze

  def setup
    FileUtils.cp(TestZipFile::TEST_ZIP2.zip_name, TEST_ZIP.zip_name)
  end

  def teardown
    File.delete(TEST_ZIP.zip_name)
    FileUtils.rm_f(UNSPLITTED_FILENAME)

    Dir["#{TEST_ZIP.zip_name}.*"].each do |zip_file_name|
      FileUtils.rm_f(zip_file_name)
    end

    FileUtils.rm_f(RESUME_ZIP)
    Dir["#{RESUME_ZIP}.*"].each { |zip_file_name| FileUtils.rm_f(zip_file_name) }
  end

  def test_split_method_respond
    assert_respond_to ::Zip::File, :split, 'Does not have split class method'
  end

  def test_split
    result = ::Zip::File.split(
      TEST_ZIP.zip_name, segment_size: 65_536, delete_original: false
    )

    return if result.nil?

    Dir["#{TEST_ZIP.zip_name}.*"].each_with_index do |zip_file_name, index|
      File.open(zip_file_name, 'rb') do |zip_file|
        zip_file.read([::Zip::SPLIT_FILE_SIGNATURE].pack('V').size) if index.zero?
        File.open(UNSPLITTED_FILENAME, 'ab') do |file|
          file << zip_file.read
        end
      end
    end

    ::Zip::File.open(UNSPLITTED_FILENAME) do |zf|
      zf.extract(ENTRY_TO_EXTRACT, EXTRACTED_FILENAME)

      assert(File.exist?(EXTRACTED_FILENAME))
      AssertEntry.assert_contents(EXTRACTED_FILENAME,
                                  zf.get_input_stream(ENTRY_TO_EXTRACT, &:read))

      File.unlink(EXTRACTED_FILENAME)

      entry = zf.get_entry(ENTRY_TO_EXTRACT)
      entry.extract(EXTRACTED_FILENAME)

      assert(File.exist?(EXTRACTED_FILENAME))
      AssertEntry.assert_contents(EXTRACTED_FILENAME,
                                  entry.get_input_stream(&:read))
    end
  end

  def test_raise_error_on_open_split_zip
    ::Zip::File.split(TEST_ZIP.zip_name, segment_size: 65_536, delete_original: false)

    assert_raises(::Zip::SplitArchiveError) do
      ::Zip::InputStream.open(TEST_ZIP_FIRST_SEGMENT, &:get_next_entry)
    end
  end

  def test_segment_count_includes_first_segment_signature
    assert_equal(
      3,
      ::Zip::File.get_segment_count_for_split(2 * SEGMENT_SIZE, SEGMENT_SIZE)
    )
    assert_equal(
      1,
      ::Zip::File.get_segment_count_for_split(
        SEGMENT_SIZE - SIGNATURE.bytesize, SEGMENT_SIZE
      )
    )
    assert_equal(
      2,
      ::Zip::File.get_segment_count_for_split(
        SEGMENT_SIZE - SIGNATURE.bytesize + 1, SEGMENT_SIZE
      )
    )
  end

  def test_split_plans_and_writes_the_same_segments_at_capacity_edge
    create_resume_zip(2 * SEGMENT_SIZE)

    callbacks = []
    result = ::Zip::File.split(
      RESUME_ZIP, segment_size: SEGMENT_SIZE, delete_original: false
    ) do |segment_count, segment_index, chunk_bytes, segment_capacity|
      callbacks << [segment_count, segment_index, chunk_bytes, segment_capacity]
    end

    assert_equal(3, result)
    assert_segment_files(RESUME_ZIP, 3)
    assert_legal_segments(RESUME_ZIP)
    assert_reassembles_to_source(RESUME_ZIP, 3)

    first_callback = callbacks.first
    assert_equal(3, first_callback[0])
    assert_equal(1, first_callback[1])
    assert_equal(SEGMENT_SIZE - SIGNATURE.bytesize, first_callback[3])
    assert(callbacks.all? { |callback| callback[0] == 3 })
    assert_equal(
      [1, 2, 3],
      callbacks.map { |callback| callback[1] }.uniq.sort
    )
  end

  def test_split_resumes_after_a_failure_and_keeps_verified_segments
    create_resume_zip(2 * SEGMENT_SIZE)

    failure = Class.new(StandardError)
    assert_raises(failure) do
      ::Zip::File.split(
        RESUME_ZIP, segment_size: SEGMENT_SIZE, delete_original: false
      ) do |segment_count, segment_index, _, _|
        raise failure, 'local failure' if segment_count == 3 && segment_index == 2
      end
    end

    assert_segment_files(RESUME_ZIP, 1)
    assert_legal_segments(RESUME_ZIP)
    assert(File.exist?("#{RESUME_ZIP}.split_state"))
    assert(File.exist?(RESUME_ZIP))

    rewritten_segments = []
    result = ::Zip::File.split(
      RESUME_ZIP, segment_size: SEGMENT_SIZE, delete_original: false
    ) do |_, segment_index, _, _|
      rewritten_segments << segment_index
    end

    assert_equal(3, result)
    assert_equal([2, 3], rewritten_segments.uniq.sort)
    assert_segment_files(RESUME_ZIP, 3)
    refute(Dir.glob("#{RESUME_ZIP}.*.tmp").any?)
    assert_legal_segments(RESUME_ZIP)
    assert_reassembles_to_source(RESUME_ZIP, 3)
    refute(File.exist?("#{RESUME_ZIP}.split_state"))
    assert(File.exist?(RESUME_ZIP))
  end

  def test_split_discards_previous_segments_when_source_is_replaced
    create_resume_zip(2 * SEGMENT_SIZE)

    failure = Class.new(StandardError)
    assert_raises(failure) do
      ::Zip::File.split(
        RESUME_ZIP, segment_size: SEGMENT_SIZE, delete_original: false
      ) do |_, segment_index, _, _|
        raise failure, 'local failure' if segment_index == 2
      end
    end

    original_first_segment = File.binread("#{RESUME_ZIP}.001")
    source_contents = File.binread(RESUME_ZIP)
    create_resume_zip(2 * SEGMENT_SIZE, replacement: true)
    assert_equal(source_contents.bytesize, File.size(RESUME_ZIP))

    rewritten_segments = []
    result = ::Zip::File.split(
      RESUME_ZIP, segment_size: SEGMENT_SIZE, delete_original: false
    ) do |_, segment_index, _, _|
      rewritten_segments << segment_index
    end

    assert_equal(3, result)
    assert_equal([1, 2, 3], rewritten_segments.uniq.sort)
    assert_segment_files(RESUME_ZIP, 3)
    assert_legal_segments(RESUME_ZIP)
    assert_reassembles_to_source(RESUME_ZIP, 3)
    refute_equal(original_first_segment, File.binread("#{RESUME_ZIP}.001"))
  end

  def test_split_deletes_the_source_only_after_all_segments_are_complete
    create_resume_zip(2 * SEGMENT_SIZE)

    failure = Class.new(StandardError)
    assert_raises(failure) do
      ::Zip::File.split(
        RESUME_ZIP, segment_size: SEGMENT_SIZE, delete_original: true
      ) { |_, segment_index, _, _| raise failure if segment_index == 2 }
    end
    assert(File.exist?(RESUME_ZIP))

    result = ::Zip::File.split(
      RESUME_ZIP, segment_size: SEGMENT_SIZE, delete_original: true
    )

    assert_equal(3, result)
    refute(File.exist?(RESUME_ZIP))
    refute(File.exist?("#{RESUME_ZIP}.split_state"))
  end

  private

  # Builds a valid, deterministic zip archive whose size fills exactly
  # `target_size` bytes by padding the stored entry.
  def create_resume_zip(target_size, replacement: false)
    FileUtils.mkdir_p(GENERATED_DIR)
    overhead = empty_stored_zip_size
    payload = resume_payload(target_size - overhead, replacement)
    stream = ::StringIO.new
    ::Zip::OutputStream.write_buffer(stream) do |zip|
      zip.put_next_entry(
        'payload.bin', '', ::Zip::ExtraField.new, ::Zip::Entry::STORED
      )
      zip.write(payload)
    end
    archive = stream.string
    assert_equal(target_size, archive.bytesize)
    File.binwrite(RESUME_ZIP, archive)
    ::Zip::File.open(RESUME_ZIP, &:close)
  end

  def empty_stored_zip_size
    stream = ::StringIO.new
    ::Zip::OutputStream.write_buffer(stream) do |zip|
      zip.put_next_entry(
        'payload.bin', '', ::Zip::ExtraField.new, ::Zip::Entry::STORED
      )
    end
    stream.string.bytesize
  end

  def resume_payload(payload_size, replacement)
    seed = replacement ? 0x5A5A5A5A : 0x12345678
    generator = Random.new(seed)
    Array.new(payload_size) { generator.rand(256) }.pack('C*')
  end

  def assert_segment_files(zip_file_name, count)
    names = Dir["#{zip_file_name}.[0-9][0-9][0-9]"]
    assert_equal((1..count).map { |index| "#{zip_file_name}.#{format('%03d', index)}" },
                 names)
  end

  def assert_legal_segments(zip_file_name)
    names = Dir["#{zip_file_name}.[0-9][0-9][0-9]"]
    names.each_with_index do |name, index|
      size = File.size(name)
      assert_operator(size, :<=, SEGMENT_SIZE)
      if index.zero?
        assert_equal(SIGNATURE, File.binread(name, SIGNATURE.bytesize))
        assert_operator(size, :>=, SIGNATURE.bytesize)
      else
        assert_operator(size, :positive?)
      end
    end
  end

  def assert_reassembles_to_source(zip_file_name, count)
    source = File.binread(zip_file_name)
    reassembled = +''
    (1..count).each do |index|
      name = "#{zip_file_name}.#{format('%03d', index)}"
      contents = File.binread(name)
      contents = contents.byteslice(SIGNATURE.bytesize..) if index == 1
      reassembled << contents
    end
    assert_equal(source, reassembled)
  end
end
