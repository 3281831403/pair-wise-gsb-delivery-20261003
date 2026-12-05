# frozen_string_literal: true

module Dalli
  ##
  # One entry's outcome in a Client#get_multi_positional result: a receipt
  # for that position of the request, in request order.
  #
  # Three states, told apart by #status (or the #hit?/#miss?/#unknown?
  # predicates):
  #
  # - :hit -- a server returned the item. #value is the stored value, which
  #   can be nil: a stored nil is a hit, not a miss. A tombstoned item (see
  #   Client#delete with the meta protocol's invalidate flag) is a hit with
  #   #stale? true, as in Client#get_multi_with_metadata.
  # - :miss -- a server answered that the key does not exist.
  # - :unknown -- no server gave a conclusion for the key: its server
  #   stopped answering and no other server could be asked. An unknown
  #   entry is never reported as a miss, so a caller that regenerates
  #   misses doesn't mistake an unanswered key for an absent one.
  #
  # #key and #req_options are the entry's key and routing-token options as
  # submitted, so two entries naming the same key with different tokens
  # keep their own receipts.
  ##
  class PositionalResult
    HIT = :hit
    MISS = :miss
    UNKNOWN = :unknown

    attr_reader :key, :status, :value, :cas, :req_options

    def initialize(key, status, value: nil, cas: 0, stale: false, req_options: nil)
      @key = key
      @status = status
      @value = value
      @cas = cas
      @stale = stale
      @req_options = req_options
      freeze
    end

    def hit?
      @status == HIT
    end

    def miss?
      @status == MISS
    end

    def unknown?
      @status == UNKNOWN
    end

    # True when a server gave a conclusion for the entry, hit or miss.
    def confirmed?
      !unknown?
    end

    # True for a tombstoned item (see Client#get_multi_with_metadata).
    def stale?
      @stale
    end
  end
end
