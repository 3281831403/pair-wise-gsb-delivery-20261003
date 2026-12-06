# frozen_string_literal: true

module MaxMind
  class DB
    # An InvalidDatabaseError means the {MaxMind
    # DB}[https://maxmind.github.io/MaxMind-DB/] file is corrupt or invalid.
    class InvalidDatabaseError < RuntimeError
      # The number of bytes the underlying read actually returned when a read
      # was short. It is nil for errors that are not tied to a short read.
      attr_accessor :observed_size
    end
  end
end
