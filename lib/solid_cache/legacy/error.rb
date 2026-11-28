# frozen_string_literal: true

module SolidCache
  module Legacy
    # Base error for problems encountered while reading entries written by an
    # older cache format. Keeping these errors separate makes corrupt legacy
    # data distinguishable from ordinary cache misses.
    class Error < StandardError
    end
  end
end