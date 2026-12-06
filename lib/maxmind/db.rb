# frozen_string_literal: true

require 'ipaddr'
require 'maxmind/db/decoder'
require 'maxmind/db/errors'
require 'maxmind/db/file_reader'
require 'maxmind/db/memory_reader'
require 'maxmind/db/metadata'

module MaxMind
  # DB provides a way to read {MaxMind DB
  # files}[https://maxmind.github.io/MaxMind-DB/].
  #
  # {MaxMind DB}[https://maxmind.github.io/MaxMind-DB/] is a binary file format
  # that stores data indexed by IP address subnets (IPv4 or IPv6).
  #
  # This class is a pure Ruby implementation of a reader for the format.
  #
  # == Example
  #
  #   require 'maxmind/db'
  #
  #   reader = MaxMind::DB.new('GeoIP2-City.mmdb', mode: MaxMind::DB::MODE_MEMORY)
  #
  #   record = reader.get('1.1.1.1')
  #   if record.nil?
  #     puts '1.1.1.1 was not found in the database'
  #   else
  #     puts record['country']['iso_code']
  #     puts record['country']['names']['en']
  #   end
  #
  #   reader.close
  class DB
    # Choose the default method to open the database. Currently the default is
    # MODE_FILE.
    MODE_AUTO = :MODE_AUTO
    # Open the database as a regular file and read on demand.
    MODE_FILE = :MODE_FILE
    # Read the database into memory. This is faster than MODE_FILE but causes
    # increased memory use.
    MODE_MEMORY = :MODE_MEMORY
    # Treat the database parameter as containing a database already read into
    # memory. It must be a binary string. This primarily exists for testing.
    #
    # @!visibility private
    MODE_PARAM_IS_BUFFER = :MODE_PARAM_IS_BUFFER

    DATA_SECTION_SEPARATOR_SIZE = 16
    private_constant :DATA_SECTION_SEPARATOR_SIZE
    METADATA_START_MARKER = "\xAB\xCD\xEFMaxMind.com".b.freeze
    private_constant :METADATA_START_MARKER
    METADATA_START_MARKER_LENGTH = 14
    private_constant :METADATA_START_MARKER_LENGTH
    METADATA_MAX_SIZE = 131_072
    private_constant :METADATA_MAX_SIZE

    # Return the metadata associated with the {MaxMind
    # DB}[https://maxmind.github.io/MaxMind-DB/]
    #
    # @return [MaxMind::DB::Metadata]
    attr_reader :metadata

    # Create a DB. A DB provides a way to read {MaxMind DB
    # files}[https://maxmind.github.io/MaxMind-DB/]. If you're performing
    # multiple lookups, it's most efficient to create one DB and reuse it.
    #
    # Once created, the DB is safe to use for lookups from multiple threads. It
    # is safe to use after forking only if you use MODE_MEMORY or if your
    # version of Ruby supports IO#pread.
    #
    # @param database [String] a path to a {MaxMind
    #   DB}[https://maxmind.github.io/MaxMind-DB/].
    #
    # @param options [Hash<Symbol, Object>] options controlling the behavior of
    #   the DB.
    #
    # @option options [Symbol] :mode Defines how to open the database. It may
    #   be one of MODE_AUTO, MODE_FILE, or MODE_MEMORY. If you don't provide
    #   one, DB uses MODE_AUTO. Refer to the definition of those constants for
    #   an explanation of their meaning.
    #
    # @option options [Integer] :max_values The maximum number of values a
    #   single record, or the metadata, may decode to. The default is 65,536.
    #   The largest records MaxMind produces decode to a few hundred values.
    #
    # @option options [Integer] :max_payload_bytes The maximum total size in
    #   bytes of the strings, bytes, and integers a single record, or the
    #   metadata, may decode. The default is 2 MiB. The largest records MaxMind
    #   produces hold about a kilobyte.
    #
    # @option options [Integer] :max_depth The maximum nesting depth of maps,
    #   arrays, and pointers in a single record, or the metadata. The default
    #   is 512.
    #
    # @raise [InvalidDatabaseError] if the database is corrupt or invalid. A
    #   database that exceeds any of the limits above raises this error from
    #   the lookup, or from this constructor if the metadata exceeds them.
    #
    # @raise [ArgumentError] if the mode or a limit is invalid.
    def initialize(database, options = {})
      options[:mode] = MODE_AUTO unless options.key?(:mode)
      limits = decoder_limits(options)

      case options[:mode]
      when MODE_AUTO, MODE_FILE
        @io = FileReader.new(database)
      when MODE_MEMORY
        @io = MemoryReader.new(database)
      when MODE_PARAM_IS_BUFFER
        @io = MemoryReader.new(database, is_buffer: true)
      else
        raise ArgumentError, 'Invalid mode'
      end

      begin
        @size = @io.size

        metadata_start = find_metadata_start
        metadata_decoder = Decoder.new(@io, metadata_start, **limits)
        metadata_map, = metadata_decoder.decode(metadata_start)
        @metadata = Metadata.new(metadata_map)
        @decoder = Decoder.new(@io, @metadata.search_tree_size +
                               DATA_SECTION_SEPARATOR_SIZE, **limits)

        # Store copies as instance variables to reduce method calls.
        @ip_version       = @metadata.ip_version
        @node_count       = @metadata.node_count
        @node_byte_size   = @metadata.node_byte_size
        @record_size      = @metadata.record_size
        @search_tree_size = @metadata.search_tree_size

        @ipv4_start = nil
        # Find @ipv4_start up front. If we don't, we either have a race to
        # get/set it or have to synchronize access.
        start_node(0)
      rescue StandardError => e
        @io.close
        raise e
      end
    end

    # Return the record for the IP address in the {MaxMind
    # DB}[https://maxmind.github.io/MaxMind-DB/]. The record can be one of
    # several types and depends on the contents of the database.
    #
    # If no record is found for the IP address, +get+ returns +nil+.
    #
    # @param ip_address [String, IPAddr] IPv4 or IPv6 address.
    #
    # @raise [ArgumentError] if you attempt to look up an IPv6 address in an
    #   IPv4-only database.
    #
    # @raise [InvalidDatabaseError] if the database is corrupt or invalid.
    #
    # @return [Object, nil]
    def get(ip_address)
      record, = get_with_prefix_length(ip_address)

      record
    end

    # Return an array containing the record for the IP address in the
    # {MaxMind DB}[https://maxmind.github.io/MaxMind-DB/] and its associated
    # network prefix length. The record can be one of several types and
    # depends on the contents of the database.
    #
    # If no record is found for the IP address, the record will be +nil+ and
    # the prefix length will be the value for the missing network.
    #
    # @param ip_address [String, IPAddr] IPv4 or IPv6 address.
    #
    # @raise [ArgumentError] if you attempt to look up an IPv6 address in an
    #   IPv4-only database.
    #
    # @raise [InvalidDatabaseError] if the database is corrupt or invalid.
    #
    # @return [Array<(Object, Integer)>]
    def get_with_prefix_length(ip_address)
      ip = normalize_ip_address(ip_address)

      # We could check the IP has the correct prefix (32 or 128) but I do not
      # for performance reasons.

      ip_version = ip.ipv6? ? 6 : 4
      reject_ipv6_in_ipv4!(ip, ip_version)

      pointer, depth = find_address_in_tree(ip, ip_version)
      return nil, depth if pointer == 0

      [resolve_data_pointer(pointer), depth]
    end

    # Return an array containing the record and network prefix length for each
    # IP address in a batch. The results are in input order and repeated
    # addresses are retained.
    #
    # Search-tree nodes are read at most once per batch when different
    # addresses share a path, and records at the same data pointer are
    # decoded once. A missing network has a +nil+ record and the prefix length
    # at which the search ended, as +get_with_prefix_length+ does.
    #
    # The addresses may be passed as an array or as separate arguments.
    #
    # @param ip_addresses [Array<String, IPAddr>, Enumerable] IPv4 or IPv6
    #   addresses. When separate arguments are used, the first address is the
    #   first result.
    #
    # @raise [BatchAddressError] if one of the addresses cannot be looked up.
    #
    # @raise [BatchLookupError] if the database is corrupt or invalid while
    #   processing the batch. The error identifies every original request
    #   that resolved to the failing path or data record.
    #
    # @return [Array<Array<(Object, Integer)>>]
    def get_many_with_prefix_length(ip_addresses, *additional_ip_addresses)
      addresses = batch_addresses(ip_addresses, additional_ip_addresses)
      node_cache = {}
      lookups = []

      addresses.each_with_index do |ip_address, index|
        ip = normalize_ip_address(ip_address)
        ip_version = ip.ipv6? ? 6 : 4
        reject_ipv6_in_ipv4!(ip, ip_version)

        pointer, depth = find_address_in_tree(ip, ip_version, node_cache)
        lookups << [index, ip_address, pointer, depth]
      rescue ArgumentError => e
        raise e if e.is_a?(BatchAddressError)

        raise BatchAddressError,
              [BatchAddressError::Request.new(index: index, ip_address: ip_address, error: e)]
      rescue InvalidDatabaseError => e
        raise e if e.is_a?(BatchLookupError)

        raise BatchLookupError,
              [BatchLookupError::Request.new(index: index, ip_address: ip_address, error: e)]
      end

      resolve_batch_records(lookups)
    end

    alias get_many get_many_with_prefix_length
    alias get_many_with_prefix_len get_many_with_prefix_length
    alias get_many_with_prefix_lengths get_many_with_prefix_length
    alias get_with_prefix_length_many get_many_with_prefix_length

    private

    IP_VERSION_TO_BIT_COUNT = {
      4 => 32,
      6 => 128,
    }.freeze
    private_constant :IP_VERSION_TO_BIT_COUNT

    def normalize_ip_address(ip_address)
      ip_address.is_a?(IPAddr) ? ip_address : IPAddr.new(ip_address)
    end

    def reject_ipv6_in_ipv4!(ip, ip_version)
      return unless ip_version == 6 && @ip_version == 4

      raise ArgumentError,
            "Error looking up #{ip}. You attempted to look up an IPv6 address in an IPv4-only database."
    end

    def batch_addresses(ip_addresses, additional_ip_addresses)
      return [ip_addresses, *additional_ip_addresses] unless additional_ip_addresses.empty?

      return ip_addresses if ip_addresses.is_a?(Array)
      return [ip_addresses] if ip_addresses.is_a?(String) || ip_addresses.is_a?(IPAddr)
      return ip_addresses.to_a if ip_addresses.respond_to?(:to_a)

      raise ArgumentError, 'ip_addresses must be an array or enumerable of addresses'
    end

    def find_address_in_tree(ip_address, ip_version, node_cache = nil)
      packed = ip_address.hton

      bit_count = IP_VERSION_TO_BIT_COUNT[ip_version]
      node = start_node(bit_count)

      node_count = @node_count

      depth = 0
      loop do
        break if depth >= bit_count || node >= node_count

        c = packed[depth >> 3].ord
        bit = 1 & (c >> (7 - (depth % 8)))
        node = node_cache ? read_node_cached(node_cache, node, bit) : read_node(node, bit)
        depth += 1
      end

      return 0, depth if node == node_count

      return node, depth if node > node_count

      raise InvalidDatabaseError, 'Invalid node in search tree'
    end

    def read_node_cached(cache, node_number, index)
      key = (node_number << 1) | index
      cache.fetch(key) do
        cache[key] = read_node(node_number, index)
      end
    end

    def resolve_batch_records(lookups)
      records = {}
      failures = {}
      failed_requests = []
      results = Array.new(lookups.length)

      lookups.each do |lookup|
        resolve_batch_record(lookup, records, failures, failed_requests, results)
      end

      unless failed_requests.empty?
        raise BatchLookupError, failed_requests,
              cause: failed_requests.first.error
      end

      results
    end

    def resolve_batch_record(lookup, records, failures, failed_requests, results)
      index, ip_address, pointer, depth = lookup
      if pointer == 0
        results[index] = [nil, depth]
        return
      end

      if failures.key?(pointer)
        failed_requests << batch_failure(index, ip_address, failures[pointer], pointer)
        return
      end

      unless records.key?(pointer)
        begin
          records[pointer] = resolve_data_pointer(pointer)
        rescue InvalidDatabaseError => e
          failures[pointer] = e
          failed_requests << batch_failure(index, ip_address, e, pointer)
          return
        end
      end

      results[index] = [records[pointer], depth]
    end

    def batch_failure(index, ip_address, error, pointer)
      BatchLookupError::Request.new(
        index: index,
        ip_address: ip_address,
        error: error,
        pointer: pointer,
      )
    end

    def start_node(length)
      return 0 if @ip_version != 6 || length == 128

      return @ipv4_start if @ipv4_start

      node = 0
      96.times do
        break if node >= @metadata.node_count

        node = read_node(node, 0)
      end

      @ipv4_start = node
    end

    # Read a record from the indicated node. Index indicates whether it's the
    # left (0) or right (1) record.
    def read_node(node_number, index)
      base_offset = node_number * @node_byte_size

      if @record_size == 24
        offset = index == 0 ? base_offset : base_offset + 3
        buf = @io.read(offset, 3)
        node_bytes = "\x00".b << buf
        return node_bytes.unpack1('N')
      end

      if @record_size == 28
        if index == 0
          buf = @io.read(base_offset, 4)
          n = buf.unpack1('N')
          last24 = n >> 8
          first4 = (n & 0xf0) << 20
          return first4 | last24
        end
        buf = @io.read(base_offset + 3, 4)
        return buf.unpack1('N') & 0x0fffffff
      end

      if @record_size == 32
        offset = index == 0 ? base_offset : base_offset + 4
        node_bytes = @io.read(offset, 4)
        return node_bytes.unpack1('N')
      end

      raise InvalidDatabaseError, "Unsupported record size: #{@record_size}"
    end

    def resolve_data_pointer(pointer)
      offset_in_file = pointer - @node_count + @search_tree_size

      if offset_in_file >= @size
        raise InvalidDatabaseError,
              'The MaxMind DB file\'s search tree is corrupt'
      end

      data, = @decoder.decode(offset_in_file)
      data
    end

    LIMIT_OPTIONS = %i[max_values max_payload_bytes max_depth].freeze
    private_constant :LIMIT_OPTIONS

    # Return the decoder limits given in +options+ as keyword arguments for
    # Decoder.new. An absent option keeps the decoder's default.
    def decoder_limits(options)
      limits = {}
      LIMIT_OPTIONS.each do |name|
        next unless options.key?(name)

        value = options[name]
        raise ArgumentError, "#{name} must be a positive integer" unless value.is_a?(Integer) && value.positive?

        limits[name] = value
      end
      limits
    end

    def find_metadata_start
      metadata_max_size = [@size, METADATA_MAX_SIZE].min

      stop_index = @size - metadata_max_size
      index = @size - METADATA_START_MARKER_LENGTH
      while index >= stop_index
        return index + METADATA_START_MARKER_LENGTH if at_metadata?(index)

        index -= 1
      end

      raise InvalidDatabaseError,
            'Metadata section not found. Is this a valid MaxMind DB file?'
    end

    def at_metadata?(index)
      @io.read(index, METADATA_START_MARKER_LENGTH) == METADATA_START_MARKER
    end

    public

    # Close the DB and return resources to the system.
    #
    # @return [void]
    def close
      @io.close
    end
  end
end
