# frozen_string_literal: true

require 'ipaddr'
require 'maxmind/db/errors'

module MaxMind
  class DB
    # Networks iterates over the networks in a {MaxMind
    # DB}[https://maxmind.github.io/MaxMind-DB/] that overlap a requested IP
    # range. Create one with DB#networks_within.
    #
    # The iterator walks the search tree by network boundaries instead of
    # enumerating individual addresses, so the cost of an iteration is
    # proportional to the number of distinct networks found, not to the
    # number of addresses they contain.
    #
    # == Example
    #
    #   reader.networks_within('1.0.0.0/8', include_empty: true).each do |result|
    #     if result.empty?
    #       puts "#{result.network} has no record"
    #     else
    #       puts "#{result.network}: #{result.record.inspect}"
    #     end
    #   end
    class Networks
      include Enumerable

      # A Result is a single network found by a Networks iteration.
      #
      # Results are produced in ascending address order and never overlap.
      # A result is clipped to the requested range: if the database holds a
      # network that extends beyond the requested range, the result covers
      # only the intersecting part.
      class Result
        # The first address of the network.
        #
        # @return [IPAddr]
        attr_reader :first

        # The last address of the network.
        #
        # @return [IPAddr]
        attr_reader :last

        # The prefix length of the network.
        #
        # @return [Integer]
        attr_reader :prefix_length

        # The record for the network, or nil if the network has no record
        # in the database. Empty networks are only produced when the
        # iteration was created with include_empty: true.
        #
        # @return [Object, nil]
        attr_reader :record

        # @!visibility private
        def initialize(first, last, prefix_length, record)
          @first = first
          @last = last
          @prefix_length = prefix_length
          @record = record
        end

        # The network as an IPAddr masked to its prefix length.
        #
        # @return [IPAddr]
        def network
          @first.mask(@prefix_length)
        end

        # True if the network has no record in the database.
        def empty?
          @record.nil?
        end

        def inspect
          "#<#{self.class.name} #{@first}/#{@prefix_length} record=#{@record.inspect}>"
        end
      end

      # A Bookmark marks a confirmed position in a Networks iteration. Save
      # the bookmark of the last result you have processed and pass it to
      # DB#networks_within as the :resume option to continue the same
      # iteration from where you left off.
      #
      # A bookmark is only valid for the same range and the same data
      # version (build_epoch) it was created from.
      class Bookmark
        # The last confirmed network, as an IPAddr masked to its prefix
        # length.
        #
        # @return [IPAddr]
        attr_reader :network

        # @!visibility private
        attr_reader :build_epoch, :range_key, :last_address

        # @!visibility private
        def initialize(build_epoch, range_key, network, last_address)
          @build_epoch = build_epoch
          @range_key = range_key
          @network = network
          @last_address = last_address
        end
      end

      # @!visibility private
      def initialize(reader, network, include_empty, resume)
        @reader = reader
        @include_empty = include_empty
        @node_count = reader.metadata.node_count
        @build_epoch = reader.metadata.build_epoch
        @anchor_node, @bit_count, @range_start, @range_end, @range_prefix_length =
          normalize_range(network)
        @range_key = [@bit_count, @range_start, @range_end].freeze
        @skip_through = -1
        apply_bookmark(resume) unless resume.nil?
        @last_result = nil
        @last_address = nil
      end

      # Iterate over the networks overlapping the requested range, yielding
      # a Result for each. Returns an Enumerator if no block is given.
      def each
        return enum_for(:each) unless block_given?

        family = @bit_count == 32 ? Socket::AF_INET : Socket::AF_INET6
        stack = [[@anchor_node, 0, 0]]
        until stack.empty?
          node, depth, subnet_start = stack.pop
          subnet_size = 1 << (@bit_count - depth)
          subnet_end = subnet_start + subnet_size - 1
          next if subnet_end < @range_start || subnet_start > @range_end

          if node < @node_count
            if depth >= @bit_count
              raise InvalidDatabaseError, 'Invalid node in search tree'
            end

            half = subnet_size >> 1
            stack << [read_node(node, 1), depth + 1, subnet_start + half]
            stack << [read_node(node, 0), depth + 1, subnet_start]
            next
          end

          empty = node == @node_count
          next if empty && !@include_empty

          first = [subnet_start, @range_start].max
          last = [subnet_end, @range_end].min
          next if last <= @skip_through

          record = empty ? nil : @reader.__send__(:resolve_data_pointer, node)
          @last_result = Result.new(
            IPAddr.new(first, family),
            IPAddr.new(last, family),
            [depth, @range_prefix_length].max,
            record,
          )
          @last_address = last
          yield @last_result
        end
        self
      end

      # A Bookmark marking every result yielded so far as confirmed, or nil
      # if nothing has been yielded yet. Pass it to DB#networks_within as
      # the :resume option to continue this iteration later.
      #
      # @return [MaxMind::DB::Networks::Bookmark, nil]
      def bookmark
        return nil if @last_result.nil?

        Bookmark.new(@build_epoch, @range_key, @last_result.network, @last_address)
      end

      private

      def read_node(node, index)
        @reader.__send__(:read_node, node, index)
      end

      def normalize_range(network)
        ip_version = @reader.metadata.ip_version

        if network.nil?
          bit_count = ip_version == 6 ? 128 : 32
          return [anchor_node(bit_count), bit_count, 0, (1 << bit_count) - 1, 0]
        end

        ip = network.is_a?(IPAddr) ? network : IPAddr.new(network)
        bit_count = ip.ipv4? ? 32 : 128
        if bit_count == 128 && ip_version == 4
          raise ArgumentError,
                "Error iterating #{ip}. You attempted to iterate an IPv6 range in an IPv4-only database."
        end

        prefix_length = ip.prefix
        range_start = ip.to_i
        range_end = range_start + (1 << (bit_count - prefix_length)) - 1
        [anchor_node(bit_count), bit_count, range_start, range_end, prefix_length]
      end

      def anchor_node(bit_count)
        return 0 if bit_count == 128

        @reader.__send__(:start_node, 32)
      end

      def apply_bookmark(bookmark)
        unless bookmark.is_a?(Bookmark)
          raise ArgumentError,
                'resume must be a Bookmark returned by Networks#bookmark'
        end
        if bookmark.build_epoch != @build_epoch
          raise ArgumentError,
                "The bookmark was saved from data version (build_epoch) #{bookmark.build_epoch} " \
                "but this database is version #{@build_epoch}. A saved position cannot be " \
                'resumed from a different data version.'
        end
        if bookmark.range_key != @range_key
          raise ArgumentError,
                'The bookmark was saved from an iteration over a different range.'
        end
        @skip_through = bookmark.last_address
      end
    end
  end
end
