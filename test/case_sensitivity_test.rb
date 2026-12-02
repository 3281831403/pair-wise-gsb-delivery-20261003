# frozen_string_literal: true

require_relative 'test_helper'

require_relative 'helpers/assert_entry'
require_relative 'helpers/common_zipfile_fixtures'

class ZipCaseSensitivityTest < Minitest::Test
  include CommonZipFileFixture

  SRC_FILES = [
    ['test/data/file1.txt', 'testfile.rb'],
    ['test/data/file2.txt', 'testFILE.rb']
  ].freeze

  def teardown
    ::Zip.reset!
  end

  # Ensure that everything functions normally when +case_insensitive_match = false+
  def test_add_case_sensitive
    ::Zip.case_insensitive_match = false

    SRC_FILES.each { |(fn, _en)| assert(::File.exist?(fn)) }
    zf = ::Zip::File.new(EMPTY_FILENAME, create: true)

    SRC_FILES.each { |fn, en| zf.add(en, fn) }
    zf.close

    zf_read = ::Zip::File.new(EMPTY_FILENAME)
    assert_equal(SRC_FILES.size, zf_read.entries.length)
    SRC_FILES.each_with_index do |a, i|
      assert_equal(a.last, zf_read.entries[i].name)
      AssertEntry.assert_contents(a.first,
                                  zf_read.get_input_stream(a.last, &:read))
    end
  end

  # Ensure that names are treated case insensitively when adding files and +case_insensitive_match = false+
  def test_add_case_insensitive
    ::Zip.case_insensitive_match = true

    SRC_FILES.each { |(fn, _en)| assert(::File.exist?(fn)) }
    zf = ::Zip::File.new(EMPTY_FILENAME, create: true)

    error = assert_raises Zip::EntryExistsError do
      SRC_FILES.each { |fn, en| zf.add(en, fn) }
    end
    assert_match(/'add'/, error.message)
  end

  # Ensure that names are treated case insensitively when reading files and +case_insensitive_match = true+
  def test_add_case_sensitive_read_case_insensitive
    ::Zip.case_insensitive_match = false

    SRC_FILES.each { |(fn, _en)| assert(::File.exist?(fn)) }
    zf = ::Zip::File.new(EMPTY_FILENAME, create: true)

    SRC_FILES.each { |fn, en| zf.add(en, fn) }
    zf.close

    ::Zip.case_insensitive_match = true

    zf_read = ::Zip::File.new(EMPTY_FILENAME)
    assert_equal(SRC_FILES.collect { |_fn, en| en.downcase }.uniq.size, zf_read.entries.length)
    assert_equal(SRC_FILES.last.last.downcase, zf_read.entries.first.name.downcase)
    AssertEntry.assert_contents(
      SRC_FILES.last.first, zf_read.get_input_stream(SRC_FILES.last.last, &:read)
    )
  end

  # Two archives open in the same process keep their own name-matching
  # rules, regardless of how the global default changes after they are
  # opened: a release archive that must match names exactly, and a
  # Windows-generated scan that needs case-insensitive lookups.
  def test_per_archive_case_sensitivity_independent_of_global_default
    release_io = build_zip_buffer('Readme' => 'release readme', 'README' => 'release README')
    legacy_io  = build_zip_buffer('Readme' => 'legacy readme')

    release = ::Zip::File.open_buffer(release_io, case_insensitive_match: false)
    ::Zip.case_insensitive_match = true # Global default flips after release is opened.
    legacy = ::Zip::File.open_buffer(legacy_io, case_insensitive_match: true)
    ::Zip.case_insensitive_match = false # And flips again before any lookup happens.

    # The release archive still matches exactly, per its own setting.
    assert_nil(release.find_entry('readme'))
    assert_equal('Readme', release.find_entry('Readme').name)
    assert_equal('README', release.find_entry('README').name)

    # The legacy scan still finds its unique case-folded match.
    assert_equal('Readme', legacy.find_entry('readme').name)
    assert_equal('legacy readme', legacy.read('readme'))
  ensure
    release.close
    legacy.close
  end

  # Enabling compatible (case-insensitive) lookup on an archive that holds
  # both casings of a name exposes both as ambiguous matches, without
  # altering the recorded names or their contents - including when the
  # archive is written back.
  def test_per_archive_case_insensitive_lookup_preserves_names_and_contents
    ::Zip.allow_duplicate_entry_names = true
    release_io = build_zip_buffer('Readme' => 'release readme', 'README' => 'release README')
    release = ::Zip::File.open_buffer(release_io, case_insensitive_match: false)

    assert_equal([], release.find_entry('readme'))

    release.case_insensitive_match = true
    found = release.find_entry('readme')
    assert_equal(%w[Readme README], found.map(&:name))
    assert_equal(['release readme', 'release README'], found.map { |e| release.read(e) })

    # The names recorded in the written archive are unchanged. (The
    # comment change just forces a write; the lookups above don't.)
    release.comment = 'reissued'
    written = ::Zip::File.open_buffer(release.write_buffer)
    assert_equal(%w[Readme README], written.entries.map(&:name))
    assert_equal('release readme', written.read('Readme'))
    assert_equal('release README', written.read('README'))
  ensure
    release.close
  end

  # With case-insensitive matching active on an archive, removing one of
  # several case-folded equivalent entries must not take its siblings
  # with it, and appending must not replace them either.
  def test_per_archive_case_insensitive_add_and_delete_keep_folded_siblings
    ::Zip.allow_duplicate_entry_names = true
    release_io = build_zip_buffer('Readme' => 'release readme', 'README' => 'release README')
    release = ::Zip::File.open_buffer(release_io, case_insensitive_match: true)

    # Delete one of the two equivalent candidates, by identity.
    release.remove(release.find_entry('readme').first)
    remaining = release.find_entry('readme')
    assert_equal(%w[README], remaining.map(&:name))
    assert_equal('release README', release.read(remaining.first))

    # Appending to the same archive leaves the folded sibling alone.
    release.get_output_stream('Changes') { |io| io.write('changelog') }
    assert_equal(%w[README Changes], release.entries.map(&:name))

    written = ::Zip::File.open_buffer(release.write_buffer)
    assert_equal(%w[README Changes], written.entries.map(&:name))
    assert_equal('release README', written.read('README'))
  ensure
    release.close
  end

  private

  # Builds a small zip archive in memory and returns it as a StringIO.
  def build_zip_buffer(entries)
    io = ::StringIO.new
    ::Zip::File.open_buffer(io, create: true) do |zf|
      entries.each do |name, content|
        zf.get_output_stream(name) { |entry_io| entry_io.write(content) }
      end
    end
    io.rewind
    io
  end

  def assert_contains(zip_file, entry_name, filename = entry_name)
    refute_nil(
      zip_file.entries.detect { |e| e.name == entry_name },
      "entry #{entry_name} not in #{zip_file.entries.join(', ')} in zip file #{zip_file}"
    )
    assert_entry_contents(zip_file, entry_name, filename) if File.exist?(filename)
  end
end
