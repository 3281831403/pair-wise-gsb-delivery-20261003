# frozen_string_literal: true

require 'tmpdir'
require 'fileutils'

require_relative 'test_helper'

# A locally defined error so failures can be attributed precisely and so the
# tests never depend on a built-in exception type.
class TransactionTestError < StandardError; end

# Verifies the transactional entry point on Zip::File. A transaction publishes
# the whole block's work atomically and, on failure, leaves the previously
# committed archive untouched while releasing every staging resource.
class ZipFileTransactionTest < Minitest::Test
  def setup
    @dir = Dir.mktmpdir
    @zip_name = File.join(@dir, 'archive.zip')

    ::Zip::File.open(@zip_name, create: true) do |zf|
      zf.get_output_stream('manifest.txt') { |f| f.write 'OLD' }
    end

    @original_bytes = File.binread(@zip_name)
  end

  def teardown
    FileUtils.remove_entry(@dir) if File.directory?(@dir)
    ::Zip.reset!
  end

  def test_requires_a_block
    error = assert_raises(ArgumentError) do
      ::Zip::File.transaction(@zip_name)
    end
    assert_match(/block/, error.message)
    assert_equal(@original_bytes, File.binread(@zip_name))
  end

  def test_commits_all_changes_when_the_block_completes
    ::Zip::File.transaction(@zip_name) do |zf|
      zf.get_output_stream('manifest.txt') { |f| f.write 'NEW' }
      zf.get_output_stream('second.txt') { |f| f.write 'SECOND' }
    end

    ::Zip::File.open(@zip_name) do |zf|
      assert_equal(2, zf.size)
      assert_equal('NEW', zf.read('manifest.txt'))
      assert_equal('SECOND', zf.read('second.txt'))
    end
  end

  def test_failure_after_first_write_keeps_the_original_archive
    error = assert_raises(TransactionTestError) do
      ::Zip::File.transaction(@zip_name) do |zf|
        zf.get_output_stream('manifest.txt') { |f| f.write 'NEW' }
        raise TransactionTestError, 'failed while preparing the second item'
      end
    end

    assert_equal('failed while preparing the second item', error.message)
    assert_equal(@original_bytes, File.binread(@zip_name))

    ::Zip::File.open(@zip_name) do |zf|
      assert_equal(1, zf.size)
      assert_equal('OLD', zf.read('manifest.txt'))
    end
  end

  def test_failure_releases_all_staging_files
    assert_raises(TransactionTestError) do
      ::Zip::File.transaction(@zip_name) do |zf|
        zf.get_output_stream('manifest.txt') { |f| f.write 'NEW' }
        zf.get_output_stream('open_item.txt').write('partial')
        raise TransactionTestError, 'boom'
      end
    end

    assert_equal([File.basename(@zip_name)], Dir.children(@dir))
  end

  def test_successful_retry_after_a_failed_attempt
    assert_raises(TransactionTestError) do
      ::Zip::File.transaction(@zip_name) do |zf|
        zf.get_output_stream('manifest.txt') { |f| f.write 'NEW' }
        raise TransactionTestError, 'first attempt fails'
      end
    end

    ::Zip::File.transaction(@zip_name) do |zf|
      zf.get_output_stream('manifest.txt') { |f| f.write 'NEW' }
      zf.get_output_stream('second.txt') { |f| f.write 'SECOND' }
    end

    ::Zip::File.open(@zip_name) do |zf|
      assert_equal(2, zf.size)
      assert_equal('NEW', zf.read('manifest.txt'))
      assert_equal('SECOND', zf.read('second.txt'))
    end
  end

  def test_a_reader_opened_before_commit_keeps_seeing_the_original_data
    reader = ::Zip::File.new(@zip_name)

    ::Zip::File.transaction(@zip_name) do |zf|
      zf.get_output_stream('manifest.txt') { |f| f.write 'NEW' }
      # While the transaction is still in progress the archive on disk is
      # untouched, so a handle opened earlier keeps reading the original data.
      assert_equal('OLD', reader.read('manifest.txt'))
    end
  end

  def test_an_unclosed_output_stream_fails_observably_without_changing_the_archive
    dangling = nil

    error = assert_raises(::Zip::TransactionError) do
      ::Zip::File.transaction(@zip_name) do |zf|
        dangling = zf.get_output_stream('open_item.txt')
        dangling.write('partial')
      end
    end

    assert_match(/output stream\(s\) still open/, error.message)
    assert_includes(error.message, 'open_item.txt')
    assert(dangling.closed?, 'the dangling output stream must be closed on failure')
    assert_equal(@original_bytes, File.binread(@zip_name))
    assert_equal([File.basename(@zip_name)], Dir.children(@dir))
  end

  def test_replace_failure_keeps_the_existing_archive_and_clears_staging_files
    # A regular file where a directory is expected makes both the staging file
    # creation and the final rename impossible.
    blocker = File.join(@dir, 'blocker')
    File.binwrite(blocker, 'not a directory')
    unreachable = File.join(blocker, 'inside.zip')

    assert_raises(SystemCallError) do
      ::Zip::File.transaction(unreachable, create: true) do |zf|
        zf.get_output_stream('item.txt') { |f| f.write 'data' }
      end
    end

    assert_equal(@original_bytes, File.binread(@zip_name))
    assert_equal(['archive.zip', 'blocker'].sort, Dir.children(@dir).sort)
  end

  def test_open_keeps_its_original_commit_lifecycle
    # The legacy entry point still commits on block exit, even when the block
    # raises, so existing callers are unaffected.
    assert_raises(TransactionTestError) do
      ::Zip::File.open(@zip_name) do |zf|
        zf.get_output_stream('partial.txt') { |f| f.write 'PARTIAL' }
        raise TransactionTestError, 'legacy block failure'
      end
    end

    ::Zip::File.open(@zip_name) do |zf|
      assert_equal(%w[manifest.txt partial.txt], zf.entries.map(&:name).sort)
      assert_equal('PARTIAL', zf.read('partial.txt'))
    end
  end
end
