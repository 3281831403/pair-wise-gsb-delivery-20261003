# frozen_string_literal: true

module Dalli
  ##
  # The checkable outcome of a Client#fetch_with_lock_result call whose block
  # ran. The block only runs when this client won the recache race, so an
  # instance always represents a won race; it additionally records whether the
  # regenerated value actually made it back into the cache slot the lock was
  # taken on.
  #
  # A long-running block gives the router time to move the key to another
  # server, or gives another client time to finish the same refresh. The value
  # is still handed to the caller (see #value), but it must not silently
  # overwrite a slot this client no longer owns. #stored? reports what really
  # happened and the predicates make the reason a write was skipped inspectable:
  #
  # - #route_changed?: the ring's routing generation changed, so the key now
  #   routes to a different layout than the one that granted the lock. Matching
  #   CAS values across the two servers prove nothing because each server keeps
  #   its own CAS counter, so no write is attempted on the new server.
  # - #superseded?: the route stayed put, but the locked slot's CAS changed
  #   while the block ran, so another writer completed the refresh first and
  #   the compare-and-swap declined to overwrite it.
  ##
  class RecacheResult
    attr_reader :value, :cas, :stored_cas, :routing_generation

    # @param value [Object] the value the block computed, returned to the
    #   caller whether or not it was stored
    # @param cas [Integer] the CAS of the locked slot when the recache race was
    #   won; the compare-and-swap only stores while this still matches
    # @param stored [Boolean] whether the value was written into the locked
    #   slot
    # @param stored_cas [Integer, nil] the CAS the stored item now holds, or
    #   nil when the write was skipped or declined
    # @param routing_generation [Integer] the ring's routing generation when
    #   the race was won
    # @param route_changed [Boolean] whether the routing generation changed
    #   before the write
    # @param superseded [Boolean] whether the slot's CAS changed before the
    #   write while the route stayed the same
    def initialize(value:, cas:, stored:, stored_cas: nil, routing_generation: nil,
                   route_changed: false, superseded: false)
      raise ArgumentError, 'a stored result must carry its new CAS' if stored && stored_cas.nil?
      raise ArgumentError, 'a result cannot be both route-changed and superseded' if route_changed && superseded

      @value = value
      @cas = cas
      @stored = stored
      @stored_cas = stored_cas
      @routing_generation = routing_generation
      @route_changed = route_changed
      @superseded = superseded

      freeze
    end

    # True when the regenerated value was written into the cache slot the lock
    # was taken on.
    def stored?
      @stored
    end

    # True when the key's route moved to another ring layout while the block
    # ran, so no write was attempted on the new server.
    def route_changed?
      @route_changed
    end

    # True when the route was unchanged but another writer changed the locked
    # slot's CAS first, so the compare-and-swap declined to store.
    def superseded?
      @superseded
    end
  end
end
