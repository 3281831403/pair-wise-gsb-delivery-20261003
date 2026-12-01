# frozen_string_literal: true

require "stringio"
require "shrine/storage/memory"

# A read-once, sequential stream that cannot be rewound. It records how many
# times it was opened and closed, which allows tests to assert that mirroring
# doesn't rely on rewinding the original input and that closing ownership
# stays stable.
class SequentialIO
  attr_reader :close_count, :read_count

  def initialize(content)
    @io          = StringIO.new(content)
    @close_count = 0
    @read_count  = 0
  end

  def read(*)
    @read_count += 1
    @io.read(*)
  end

  def eof?
    @io.eof?
  end

  def close
    @close_count += 1
  end

  def rewind
    raise IOError, "sequential streams cannot be rewound"
  end

  def respond_to_missing?(name, include_private = false)
    @io.respond_to?(name, include_private) || super
  end

  def method_missing(name, *arguments, &block)
    @io.send(name, *arguments, &block)
  end
end

# A local in-memory storage whose uploads can be made to fail deterministically
# for selected object ids. Failures happen while the input is being consumed,
# which is the point at which a real network/disk write would fail.
class FailingMemoryStorage < Shrine::Storage::Memory
  def initialize(*)
    super
    @failures = Hash.new(0)
    @attempts = Hash.new(0)
  end

  # Makes the next `times` uploads for the given id raise while reading.
  def fail_upload(id, times = 1)
    @failures[id] += times
  end

  def upload(io, id, **)
    @attempts[id] += 1

    if @failures[id].positive?
      @failures[id] -= 1
      io.read # consume the input like a real storage would
      raise RuntimeError, "upload to mirror failed for #{id.inspect}"
    end

    super
  end

  def upload_attempts
    @attempts
  end
end
