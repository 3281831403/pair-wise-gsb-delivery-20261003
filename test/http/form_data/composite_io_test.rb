# frozen_string_literal: true

require "test_helper"

# Readable component that cannot be repositioned (no `#seek`/`#tell`).
class UnseekableIO
  def initialize(content)
    @io = StringIO.new(content)
  end

  def read(length = nil, outbuf = nil)
    @io.read(length, outbuf)
  end

  def size
    @io.size
  end
end

# Readable component whose position query always fails (e.g. a pipe).
class TellFailingIO < UnseekableIO
  # Claims positioning support, but actually cannot report a position.
  def seek(...)
    super
  end

  def tell
    raise Errno::ESPIPE
  end
end

class FormDataCompositeIOTest < Minitest::Test
  cover "HTTP::FormData::CompositeIO*"

  def setup
    @ios = ["Hello", " ", "", "world", "!"].map { |s| StringIO.new(s) }
    @composite_io = HTTP::FormData::CompositeIO.new(@ios)
  end

  def test_accepts_ios_and_strings
    io = HTTP::FormData::CompositeIO.new(["Hello ", StringIO.new("world!")])

    assert_equal "Hello world!", io.read
  end

  def test_rejects_invalid_io_types
    error = assert_raises(ArgumentError) { HTTP::FormData::CompositeIO.new(%i[hello world]) }

    assert_includes error.message, ":hello"
    assert_includes error.message, "is neither a String nor an IO object"
  end

  def test_error_message_contains_inspect
    obj = Object.new
    def obj.inspect = "INVALID_IO_INSPECT"
    def obj.to_s = "INVALID_IO_TO_S"

    error = assert_raises(ArgumentError) { HTTP::FormData::CompositeIO.new([obj]) }

    assert_includes error.message, "INVALID_IO_INSPECT"
  end

  def test_reads_all_data
    assert_equal "Hello world!", @composite_io.read
  end

  def test_reads_partial_data
    assert_equal "Hel", @composite_io.read(3)
    assert_equal "lo", @composite_io.read(2)
    assert_equal " ", @composite_io.read(1)
    assert_equal "world!", @composite_io.read(6)
  end

  def test_returns_empty_string_when_exhausted_without_length
    @composite_io.read

    assert_equal "", @composite_io.read
  end

  def test_returns_nil_when_exhausted_with_length
    @composite_io.read

    assert_nil @composite_io.read(3)
  end

  def test_reads_partial_data_with_buffer
    outbuf = +""

    assert_equal "Hel", @composite_io.read(3, outbuf)
    assert_equal "lo", @composite_io.read(2, outbuf)
    assert_equal " ", @composite_io.read(1, outbuf)
    assert_equal "world!", @composite_io.read(6, outbuf)
  end

  def test_fills_buffer_with_retrieved_content
    outbuf = +""
    @composite_io.read(3, outbuf)

    assert_equal "Hel", outbuf
    @composite_io.read(2, outbuf)

    assert_equal "lo", outbuf
    @composite_io.read(1, outbuf)

    assert_equal " ", outbuf
    @composite_io.read(6, outbuf)

    assert_equal "world!", outbuf
  end

  def test_clears_buffer_when_exhausted_with_length
    outbuf = +"content"
    @composite_io.read

    assert_nil @composite_io.read(3, outbuf)
    assert_equal "", outbuf
  end

  def test_returns_binary_encoding
    io = HTTP::FormData::CompositeIO.new(%w[Janko Marohnić])

    assert_equal Encoding::BINARY, io.read(5).encoding
    assert_equal Encoding::BINARY, io.read(9).encoding

    io.rewind

    assert_equal Encoding::BINARY, io.read.encoding
    assert_equal Encoding::BINARY, io.read.encoding
  end

  def test_reads_data_in_bytes
    emoji = "😃"
    io = HTTP::FormData::CompositeIO.new([emoji])

    assert_equal emoji.b[0], io.read(1)
    assert_equal emoji.b[1], io.read(1)
    assert_equal emoji.b[2], io.read(1)
    assert_equal emoji.b[3], io.read(1)
  end

  def test_rewinds_all_ios
    @composite_io.read
    @composite_io.rewind

    assert_equal "Hello world!", @composite_io.read
  end

  def test_checkpoint_restore_resumes_mid_component_without_replaying_header
    header1 = "HDR1"
    header2 = "HDR2"
    io1 = StringIO.new("#{header1}abcdef")
    io2 = StringIO.new("#{header2}ghijkl")

    # The caller already skipped the local header of each component.
    io1.read(header1.bytesize)
    io2.read(header2.bytesize)

    composite = HTTP::FormData::CompositeIO.new([io1, io2])

    assert_equal "ab", composite.read(2)
    checkpoint = composite.checkpoint
    original   = composite.read # => "cdefghijkl" across the boundary

    assert_equal "cdefghijkl", original

    composite.restore(checkpoint)

    assert_equal original, composite.read

    composite.restore(checkpoint)

    assert_equal "cd", composite.read(2)
    assert_equal "ef", composite.read(2)
    assert_equal "gh", composite.read(2)
    assert_equal "ij", composite.read(2)
    assert_equal "kl", composite.read(2)
    assert_nil composite.read(1)

    # Skipped local headers stay skipped; nothing is replayed from offset 0.
    assert_equal "HDR1", io1.string[0, 4]
    assert_equal "HDR2", io2.string[0, 4]
  end

  def test_checkpoint_restores_positions_of_already_finished_components
    io1 = StringIO.new("ab")
    io2 = StringIO.new("cd")
    composite = HTTP::FormData::CompositeIO.new([io1, io2])

    assert_equal "ab", composite.read(2) # exhaust first component
    checkpoint = composite.checkpoint
    assert_equal "cd", composite.read    # move into and exhaust second

    composite.restore(checkpoint)

    assert_equal [2, 0], checkpoint.positions
    assert_equal "cd", composite.read
  end

  def test_checkpoint_is_an_immutable_snapshot
    composite = HTTP::FormData::CompositeIO.new(%w[abc def])
    composite.read(2)

    checkpoint = composite.checkpoint

    assert_instance_of HTTP::FormData::CompositeIO::Checkpoint, checkpoint
    assert_equal [2, 0], checkpoint.positions
    assert_equal 0, checkpoint.index
    assert checkpoint.frozen?
    assert_raises(FrozenError) { checkpoint.instance_variable_set(:@index, 9) }
  end

  def test_reusing_checkpoint_keeps_borrowed_ios_open
    io1 = StringIO.new("abc")
    io2 = StringIO.new("def")
    composite = HTTP::FormData::CompositeIO.new([io1, io2])
    checkpoint = composite.checkpoint

    3.times do
      composite.restore(checkpoint)
      assert_equal "abcdef", composite.read
    end

    refute io1.closed?
    refute io2.closed?
  end

  def test_checkpoint_identifies_unseekable_component
    good = StringIO.new("ab")
    bad  = UnseekableIO.new("cd")
    composite = HTTP::FormData::CompositeIO.new([good, bad])

    error = assert_raises(HTTP::FormData::CompositeIO::CheckpointError) do
      composite.checkpoint
    end

    assert_includes error.message, "index 1"
    assert_includes error.message, "UnseekableIO"
    assert_includes error.message, "#tell"
    assert_includes error.message, "#seek"
  end

  def test_failed_checkpoint_leaves_read_components_in_place
    first  = StringIO.new("ab")
    middle = UnseekableIO.new("cd")
    last   = StringIO.new("ef")
    composite = HTTP::FormData::CompositeIO.new([first, middle, last])

    assert_equal "ab", composite.read(2)

    assert_raises(HTTP::FormData::CompositeIO::CheckpointError) do
      composite.checkpoint
    end

    # Nothing moved: the consumed component stays consumed, the rest intact.
    assert_equal 2, first.pos
    assert_equal 0, last.pos
    assert_equal "cdef", composite.read
    assert_equal "ab", first.string
  end

  def test_checkpoint_reports_component_whose_tell_raises
    bad = TellFailingIO.new("ab")
    composite = HTTP::FormData::CompositeIO.new([bad])

    error = assert_raises(HTTP::FormData::CompositeIO::CheckpointError) do
      composite.checkpoint
    end

    assert_includes error.message, "index 0"
    assert_instance_of Errno::ESPIPE, error.cause
  end

  def test_restore_rejects_checkpoint_from_another_composite
    source = HTTP::FormData::CompositeIO.new(%w[abc])
    foreign = HTTP::FormData::CompositeIO.new(%w[abc])
    checkpoint = source.checkpoint

    error = assert_raises(HTTP::FormData::CompositeIO::CheckpointError) do
      foreign.restore(checkpoint)
    end

    assert_includes error.message, "does not belong to this CompositeIO"
    assert_equal "abc", foreign.read
  end

  def test_restore_rejects_non_checkpoint
    composite = HTTP::FormData::CompositeIO.new(%w[abc])

    assert_raises(HTTP::FormData::CompositeIO::CheckpointError) do
      composite.restore(Object.new)
    end
  end

  def test_rewind_still_returns_every_component_to_physical_start
    io = StringIO.new("header-body")
    io.read(7)
    composite = HTTP::FormData::CompositeIO.new([io, StringIO.new("tail")])
    composite.read

    composite.rewind

    assert_equal 0, io.pos
    assert_equal "header-bodytail", composite.read
  end

  def test_size_returns_sum_of_all_ios
    assert_equal 12, @composite_io.size
  end

  def test_size_returns_zero_for_empty
    assert_equal 0, HTTP::FormData::CompositeIO.new([]).size
  end

  def test_accepts_string_subclass
    io = HTTP::FormData::CompositeIO.new([Class.new(String).new("hello")])

    assert_equal "hello", io.read
  end

  def test_accepts_custom_io_object
    custom_io = Class.new do
      def initialize = @done = false

      def read(length = nil, outbuf = nil)
        if @done
          length ? nil : ""
        else
          @done = true
          result = +"custom"
          outbuf ? outbuf.replace(result) : result
        end
      end

      def size = 6
      def rewind = @done = false
    end.new

    assert_equal "custom", HTTP::FormData::CompositeIO.new([custom_io]).read
  end

  def test_starts_reading_from_beginning
    assert_equal "a", HTTP::FormData::CompositeIO.new(%w[abc def]).read(1)
  end

  def test_reads_across_io_boundaries
    io = HTTP::FormData::CompositeIO.new(%w[abc def])

    assert_equal "ab", io.read(2)
    assert_equal "cd", io.read(2)
    assert_equal "ef", io.read(2)
  end

  def test_skips_empty_io_in_middle
    assert_equal "abcd", HTTP::FormData::CompositeIO.new(["ab", "", "cd"]).read
  end

  def test_respects_length_exactly
    io = HTTP::FormData::CompositeIO.new(%w[abcdef ghijkl])

    assert_equal "abc", io.read(3)
    assert_equal "def", io.read(3)
    assert_equal "ghi", io.read(3)
    assert_equal "jkl", io.read(3)
    assert_nil io.read(1)
  end

  def test_length_spanning_ios
    io = HTTP::FormData::CompositeIO.new(%w[ab cd ef])

    assert_equal "abcd", io.read(4)
    assert_equal "ef", io.read(4)
  end

  def test_read_all_with_outbuf
    outbuf = +""
    io = HTTP::FormData::CompositeIO.new(["hello", " ", "world"])
    result = io.read(nil, outbuf)

    assert_equal "hello world", result
    assert_equal "hello world", outbuf
    assert_same result, outbuf
  end

  def test_read_with_outbuf_clears_previous_content
    outbuf = +"previous content"
    io = HTTP::FormData::CompositeIO.new(["new"])
    io.read(nil, outbuf)

    assert_equal "new", outbuf
  end

  def test_outbuf_encoding_forced_to_binary
    outbuf = +"hello"
    outbuf.force_encoding(Encoding::UTF_8)
    io = HTTP::FormData::CompositeIO.new(%w[Marohnić])
    io.read(5, outbuf)

    assert_equal Encoding::BINARY, outbuf.encoding
  end
end
