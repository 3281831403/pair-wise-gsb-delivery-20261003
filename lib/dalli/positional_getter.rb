# frozen_string_literal: true

module Dalli
  ##
  # Backs Client#get_multi_positional: a bulk get whose result lines up
  # with the request, one Dalli::PositionalResult per entry, rather than
  # the get_multi family's hash of the keys found.
  #
  # Entries that name the same key with the same routing tokens share one
  # physical read -- the key crosses the wire once per server round for
  # them -- but each entry keeps its own slot in the result. Entries with
  # different request options (routing tokens, raw) are different
  # physical reads, asked separately.
  #
  # A read's outcome is confirmed (hit or miss) once its server answers
  # it, and stays unconfirmed when no server gives a conclusion. A
  # transient network error retries the unconfirmed reads only; confirmed
  # reads keep the metadata they already got. A server that stays
  # unreachable leaves its reads unconfirmed rather than failing the
  # batch.
  ##
  class PositionalGetter
    # One physical read: the entries sharing it differ only in where they
    # sit in the request.
    class Read
      attr_reader :wire_key, :req_options
      attr_accessor :metadata

      def initialize(wire_key, req_options)
        @wire_key = wire_key
        @req_options = req_options
        @metadata = nil
      end

      def confirmed?
        !@metadata.nil?
      end

      # What shapes one physical read beyond its key: the routing tokens
      # and whether values come back raw. One multi-get request carries a
      # single set of these for all its keys, so reads are grouped by
      # them, and entries differing in them can't share a read.
      def self.request_flags(req_options)
        [req_options&.[](:p_token), req_options&.[](:l_token), req_options&.[](:raw) ? true : false]
      end

      def request_id
        self.class.request_flags(req_options)
      end
    end

    # One requested entry: its caller-facing key and options, and the
    # physical read answering it
    Slot = Struct.new(:key, :req_options, :read)

    def initialize(ring, key_manager)
      @ring = ring
      @key_manager = key_manager
    end

    # entries: an array of [caller_key, req_options] pairs. Returns one
    # PositionalResult per entry, in entry order.
    def process(entries)
      @ring.lock do
        reads_by_id = {}
        slots = entries.map { |key, req_options| slot_for(key, req_options, reads_by_id) }
        confirm_with_retry(reads_by_id.values)
        slots.map { |slot| result_for(slot) }
      end
    end

    private

    # A transient network error retries the reads still unconfirmed; the
    # reads confirmed so far keep their metadata, so a retry never asks
    # for them again
    def confirm_with_retry(reads)
      confirm(reads)
    rescue Dalli::RetryableNetworkError => e
      Dalli.logger.debug { e.inspect }
      Dalli.logger.debug { 'retrying positional get because of network error' }
      retry
    end

    def slot_for(key, req_options, reads_by_id)
      wire_key = @key_manager.validate_key(key.to_s)
      read_id = [@key_manager.bytes_form(wire_key), *Read.request_flags(req_options)]
      read = (reads_by_id[read_id] ||= Read.new(wire_key, req_options))
      Slot.new(key, req_options, read)
    end

    # Asks each server for the reads it can answer until every read is
    # confirmed or a round confirms nothing more. A read with no live
    # server to go to stays unconfirmed, as does a read whose server
    # keeps failing.
    def confirm(reads)
      loop do
        pending = reads.reject(&:confirmed?)
        return if pending.empty?

        progressed = failed = false
        reads_by_server(pending).each do |server, server_reads|
          server_reads.group_by(&:request_id).each_value do |request_reads|
            outcome = request_read_group(server, request_reads)
            progressed ||= outcome == :confirmed
            failed ||= outcome == :failed
          end
        end
        # A server that failed is down for the next round, which can route
        # its keys elsewhere with failover -- its own reason to try again
        return unless progressed || failed
      end
    end

    # Groups the pending reads by the server their key routes to now: a
    # retry after a failure can route a key elsewhere with failover, and
    # a key with no live server is left out, staying unconfirmed.
    def reads_by_server(pending)
      alive_cache = {}.compare_by_identity
      groups = pending.group_by do |read|
        @ring.server_for_key(read.wire_key, alive_cache)
      rescue Dalli::RingError
        nil
      end
      groups.delete(nil)
      groups
    end

    # One read_multi_with_status_req per (server, request shape): the
    # reply confirms each read it names, hit or miss. A read the server
    # doesn't answer stays unconfirmed, as does the whole group when the
    # server fails -- a terminal failure is this group's, not the batch's.
    def request_read_group(server, reads)
      reads_by_wire_key = reads.to_h { |read| [@key_manager.bytes_form(read.wire_key), read] }
      confirmed = 0
      server.request(:read_multi_with_status_req, reads.map(&:wire_key), reads.first.req_options)
            .each_pair do |key, metadata|
        read = @key_manager.caller_key(reads_by_wire_key, key)
        next if read.nil? || read.confirmed?

        read.metadata = metadata
        confirmed += 1
      end
      confirmed.positive? ? :confirmed : :unanswered
    rescue Dalli::RetryableNetworkError, Dalli::UnmarshalError, Dalli::DeadlineExceededError
      raise
    rescue Dalli::NetworkError => e
      # The server is down now, which can route its keys elsewhere next
      # round; see confirm
      Dalli.logger.debug { e.inspect }
      Dalli.logger.debug { "unable to get keys for server #{server.name}" }
      :failed
    rescue Dalli::DalliError => e
      # Not a connection failure (a reply that can't be trusted, a server
      # error): the reads stay unconfirmed, but re-asking would get the
      # same answer, so this doesn't count as a reason to try again
      Dalli.logger.debug { e.inspect }
      Dalli.logger.debug { "unable to get keys for server #{server.name}" }
      :unanswered
    end

    def result_for(slot)
      metadata = slot.read.metadata
      return PositionalResult.new(slot.key, PositionalResult::UNKNOWN, req_options: slot.req_options) unless metadata

      status = metadata[:miss] ? PositionalResult::MISS : PositionalResult::HIT
      PositionalResult.new(slot.key, status, value: metadata[:value], cas: metadata[:cas],
                           stale: metadata[:stale], req_options: slot.req_options)
    end
  end
end
