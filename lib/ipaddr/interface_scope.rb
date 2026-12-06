# frozen_string_literal: true

class IPAddr
  class InterfaceScopeError < Error; end
  class MissingInterfaceZoneError < InterfaceScopeError; end
  class UnknownInterfaceAliasError < InterfaceScopeError; end
  class AmbiguousInterfaceAliasError < InterfaceScopeError; end

  # An immutable, caller-supplied mapping from numeric interface indexes
  # to interface names. No operating-system interface lookup is made.
  class InterfaceDeclarations
    DIGIT_PATTERN = /\A\d+\z/.freeze
    ZONE_NAME_PATTERN = /\A[-0-9A-Za-z._~]+\z/.freeze

    attr_reader :entries, :index_names, :name_indexes

    def initialize(declarations = {})
      @entries = []
      @index_names = {}
      @name_indexes = {}

      normalized_pairs(declarations).each do |index, name|
        index = normalize_index(index)
        name = normalize_name(name)
        if index.nil? || name.nil?
          raise InterfaceScopeError, "interface declarations require a numeric index and a zone name"
        end
        if @index_names.key?(index) && @index_names[index] != name
          raise InterfaceScopeError,
                "interface index #{index} has conflicting names: " \
                "#{@index_names[index].inspect} and #{name.inspect}"
        end

        @entries << [index, name]
        @index_names[index] = name
        names = @name_indexes[name] ||= []
        names << index unless names.include?(index)
      end

      @name_indexes.each_value(&:sort!)
      @name_indexes.each_value(&:freeze)
      @entries.freeze
      @index_names.freeze
      @name_indexes.freeze
    end

    def self.coerce(declarations)
      case declarations
      when InterfaceDeclarations
        declarations
      when InterfaceAliasRegistry
        declarations.current
      when nil
        new
      when Hash, Array
        new(declarations)
      else
        raise InterfaceScopeError,
              "interface declarations must be a Hash, Array, or IPAddr::InterfaceDeclarations"
      end
    end

    def name_for_index(index)
      @index_names[normalize_index(index)]
    end

    def indexes_for_name(name)
      @name_indexes[normalize_name(name)] || []
    end

    def resolve_zone(zone)
      InterfaceResolution.resolve(zone, self)
    end

    def to_h
      @index_names.dup
    end

    def inspect
      "#<#{self.class}: #{@index_names.inspect}>"
    end

    private

    def normalized_pairs(declarations)
      case declarations
      when Hash
        declarations.map { |key, value| normalize_pair(key, value) }
      when Array
        declarations.map do |entry|
          case entry
          when Array
            normalize_pair(entry[0], entry[1])
          when Hash
            key = entry[:index] || entry['index'] || entry[:interface_index] || entry['interface_index']
            value = entry[:name] || entry['name'] || entry[:alias] || entry['alias']
            normalize_pair(key, value)
          else
            raise InterfaceScopeError, "unsupported interface declaration entry: #{entry.inspect}"
          end
        end
      else
        raise InterfaceScopeError, "interface declarations must be a Hash or Array"
      end
    end

    def normalize_pair(key, value)
      if integer_key?(key)
        [key.is_a?(Integer) ? key : key.to_i, value]
      elsif integer_key?(value)
        [value.is_a?(Integer) ? value : value.to_i, key]
      else
        [key, value]
      end
    end

    def integer_key?(value)
      (value.is_a?(Integer) && value >= 0) ||
        (value.is_a?(String) && DIGIT_PATTERN.match?(value))
    end

    def normalize_index(value)
      return value if value.is_a?(Integer) && value >= 0
      return value.to_i if value.is_a?(String) && DIGIT_PATTERN.match?(value)
      nil
    end

    def normalize_name(value)
      name = value.to_s.sub(/\A%/, '')
      ZONE_NAME_PATTERN.match?(name) ? name : nil
    end
  end

  # The distinguishable result of interpreting one zone spelling against
  # a frozen set of caller declarations.
  class InterfaceResolution
    attr_reader :status, :input_kind, :requested_zone, :zone_token,
                :interface_index, :alias_name, :candidate_indexes,
                :declarations, :message

    def initialize(attributes)
      @status = attributes.fetch(:status)
      @input_kind = attributes.fetch(:input_kind)
      @requested_zone = attributes[:requested_zone]
      @zone_token = attributes[:zone_token]
      @interface_index = attributes[:interface_index]
      @alias_name = attributes[:alias_name]
      @candidate_indexes = Array(attributes[:candidate_indexes]).freeze
      @declarations = attributes[:declarations]
      @message = attributes[:message]
      freeze
    end

    def self.resolve(zone, declarations)
      raw_zone = extract_zone(zone)
      if raw_zone.nil?
        return new(
          status: :missing_zone,
          input_kind: :missing_zone,
          requested_zone: nil,
          zone_token: nil,
          interface_index: nil,
          alias_name: nil,
          candidate_indexes: [],
          declarations: declarations,
          message: "address has no zone identifier"
        )
      end

      token = raw_zone.sub(/\A%/, '')
      input_kind = token.match?(/\A\d+\z/) ? :numeric_index : :alias_name

      if token.match?(/\A\d+\z/)
        index = token.to_i
        return new(
          status: :ok,
          input_kind: input_kind,
          requested_zone: raw_zone,
          zone_token: token,
          interface_index: index,
          alias_name: declarations.name_for_index(index),
          candidate_indexes: [index],
          declarations: declarations
        )
      end

      indexes = declarations.indexes_for_name(token)
      if indexes.size > 1
        return new(
          status: :ambiguous_alias,
          input_kind: input_kind,
          requested_zone: raw_zone,
          zone_token: token,
          interface_index: nil,
          alias_name: token,
          candidate_indexes: indexes,
          declarations: declarations,
          message: "alias #{raw_zone.inspect} is ambiguous and resolves to indexes #{indexes.inspect}"
        )
      end

      if indexes.size == 1
        return new(
          status: :ok,
          input_kind: input_kind,
          requested_zone: raw_zone,
          zone_token: token,
          interface_index: indexes.first,
          alias_name: token,
          candidate_indexes: indexes,
          declarations: declarations
        )
      end

      if declarations.to_h.empty?
        return new(
          status: :ok,
          input_kind: input_kind,
          requested_zone: raw_zone,
          zone_token: token,
          interface_index: nil,
          alias_name: token,
          candidate_indexes: [],
          declarations: declarations
        )
      end

      new(
        status: :unknown_alias,
        input_kind: input_kind,
        requested_zone: raw_zone,
        zone_token: token,
        interface_index: nil,
        alias_name: token,
        candidate_indexes: [],
        declarations: declarations,
        message: "unknown interface alias #{raw_zone.inspect}; no caller declaration maps that name"
      )
    end

    def self.extract_zone(value)
      case value
      when IPAddr
        value.zone_id
      when String
        if value =~ /(%[-0-9A-Za-z._~]+)\z/
          $1
        elsif value.match?(/\A[-0-9A-Za-z._~]+\z/)
          "%#{value}"
        end
      end
    end

    def ok?
      @status == :ok
    end

    def canonical_zone
      return nil if @status == :missing_zone
      return "%#{@alias_name}" if @alias_name
      return "%#{@interface_index}" if @interface_index
      @requested_zone
    end

    def to_h
      {
        status: @status,
        input_kind: @input_kind,
        requested_zone: @requested_zone,
        canonical_zone: canonical_zone,
        interface_index: @interface_index,
        alias_name: @alias_name,
        candidate_indexes: @candidate_indexes,
        message: @message
      }
    end
  end

  # The result of asking an InterfaceScope whether one address belongs.
  class InterfaceMembership
    attr_reader :status, :matched, :input, :address, :resolution,
                :scope_resolution, :numeric_covered, :query_begin,
                :query_end, :message

    def initialize(attributes)
      @status = attributes.fetch(:status)
      @matched = attributes.fetch(:matched)
      @input = attributes[:input]
      @address = attributes[:address]
      @resolution = attributes[:resolution]
      @scope_resolution = attributes[:scope_resolution]
      @numeric_covered = attributes[:numeric_covered]
      @query_begin = attributes[:query_begin]
      @query_end = attributes[:query_end]
      @message = attributes[:message]
    end

    def to_h
      {
        status: @status,
        matched: @matched,
        input: input_text,
        address: @address&.to_s,
        numeric_covered: @numeric_covered,
        resolution: @resolution&.to_h,
        scope_resolution: @scope_resolution&.to_h,
        message: @message
      }
    end

    private

    def input_text
      case @input
      when String then @input
      when IPAddr then @input.to_s
      else @input.inspect
      end
    end
  end

  # An interface-aware range view. Membership, subrange derivation,
  # checkpoints, and endpoint output all use the same frozen declaration
  # snapshot and zone interpretation.
  class InterfaceScope
    include Enumerable

    attr_reader :network, :declarations, :target, :begin_value, :end_value,
                :prefix, :family, :origin

    def initialize(source, declarations = nil)
      @declarations = InterfaceDeclarations.coerce(declarations)
      @network = coerce_network(source)
      unless @network.ipv6?
        raise AddressFamilyError, "interface scope only supports IPv6 addresses"
      end

      numeric_range = @network.to_range
      @begin_value = numeric_range.begin.to_i
      @end_value = numeric_range.end.to_i
      @prefix = @network.prefix
      @family = Socket::AF_INET6
      @origin = :network
      @target = @declarations.resolve_zone(@network.zone_id)
      freeze
    end

    def self.from_span(begin_value, end_value, prefix, target, declarations, network, origin)
      scope = allocate
      scope.instance_variable_set(:@declarations, declarations)
      scope.instance_variable_set(:@network, network)
      scope.instance_variable_set(:@begin_value, begin_value)
      scope.instance_variable_set(:@end_value, end_value)
      scope.instance_variable_set(:@prefix, prefix)
      scope.instance_variable_set(:@family, Socket::AF_INET6)
      scope.instance_variable_set(:@origin, origin)
      scope.instance_variable_set(:@target, target)
      scope.freeze
      scope
    end

    def begin_address
      address_at(@begin_value)
    end

    alias begin begin_address

    def end_address
      address_at(@end_value)
    end

    alias end end_address

    def address_at(value)
      address = IPAddr.new(value, @family)
      zone = output_zone
      address.zone_id = zone if zone
      address
    end

    def check(value)
      input = value
      query = coerce_query(value)

      unless query.ipv6?
        return InterfaceMembership.new(
          status: :family_mismatch,
          matched: false,
          input: input,
          address: query,
          resolution: nil,
          scope_resolution: @target,
          numeric_covered: false,
          message: "interface scope only compares IPv6 addresses"
        )
      end

      resolution = @declarations.resolve_zone(query.zone_id)
      query_range = query.to_range
      query_begin = query_range.begin.to_i
      query_end = query_range.end.to_i
      numeric_covered = query_begin >= @begin_value && query_end <= @end_value

      status =
        if !@target.ok?
          @target.status
        elsif !resolution.ok?
          resolution.status
        elsif !same_interface?(@target, resolution)
          :interface_mismatch
        elsif !numeric_covered
          :out_of_range
        else
          :matched
        end

      message =
        case status
        when :matched then nil
        when :out_of_range then "address numeric range is outside this scope"
        when :interface_mismatch then "same numeric address belongs to a different interface zone"
        else nil
        end
      message ||= resolution&.message
      message ||= @target.message unless @target.ok?

      InterfaceMembership.new(
        status: status,
        matched: status == :matched,
        input: input,
        address: query,
        resolution: resolution,
        scope_resolution: @target,
        numeric_covered: numeric_covered,
        query_begin: query_begin,
        query_end: query_end,
        message: message
      )
    end

    def include?(value)
      check(value).matched
    end

    def check!(value)
      result = check(value)
      return result if result.matched

      error_class =
        case result.status
        when :missing_zone then MissingInterfaceZoneError
        when :unknown_alias then UnknownInterfaceAliasError
        when :ambiguous_alias then AmbiguousInterfaceAliasError
        else InterfaceScopeError
        end
      raise error_class, result.message || "interface scope membership failed: #{result.status}"
    end

    alias cover? include?
    alias member? include?

    def each(&block)
      return enum_for(:each) unless block_given?
      (@begin_value..@end_value).each do |value|
        yield address_at(value)
      end
    end

    def subrange(prefix_length, child_index = 0)
      prefix_length = Integer(prefix_length) unless prefix_length.is_a?(Integer)
      if prefix_length < @prefix || prefix_length > 128
        raise InvalidPrefixError, "subrange prefix must be between #{@prefix} and 128"
      end

      block_count = 2 ** (prefix_length - @prefix)
      unless child_index.is_a?(Integer) && child_index >= 0 && child_index < block_count
        raise ArgumentError, "child index must be between 0 and #{block_count - 1}"
      end

      child_size = 2 ** (128 - prefix_length)
      child_begin = @begin_value + child_index * child_size
      child_end = child_begin + child_size - 1
      self.class.from_span(
        child_begin, child_end, prefix_length, @target, @declarations,
        @network, :subrange
      )
    end

    def split
      if @prefix >= 128
        raise InvalidPrefixError, "a /128 scope cannot be split into a smaller prefix"
      end
      [subrange(@prefix + 1, 0), subrange(@prefix + 1, 1)]
    end

    def lower_half
      split.first
    end

    def upper_half
      split.last
    end

    def half(side = :upper)
      case side
      when :lower then lower_half
      when :upper then upper_half
      else raise ArgumentError, "side must be :lower or :upper"
      end
    end

    def checkpoint(position = @begin_value, label = nil)
      unless position.is_a?(Integer) && position.between?(@begin_value, @end_value)
        raise ArgumentError, "checkpoint position is outside this scope"
      end
      InterfaceCheckpoint.new(self, position, label)
    end

    def checkpoint_at_offset(offset, label = nil)
      checkpoint(@begin_value + offset, label)
    end

    def cursor(position = @begin_value)
      InterfaceCursor.new(self, position)
    end

    def endpoint_reports
      [
        endpoint_report(:begin, @begin_value, :range_begin, @target.input_kind),
        endpoint_report(:end, @end_value, :range_end, @target.input_kind)
      ]
    end

    def to_h
      {
        origin: @origin,
        network: @network&.to_s,
        family: @family,
        prefix: @prefix,
        begin: begin_address.to_s,
        end: end_address.to_s,
        declarations: @declarations.to_h,
        target: @target.to_h,
        endpoints: endpoint_reports,
        status: @target.status
      }
    end

    def inspect
      "#<#{self.class}: #{begin_address}..#{end_address} " \
      "#{@target.canonical_zone || @target.requested_zone}>"
    end

    private

    def coerce_network(source)
      case source
      when IPAddr then source
      when String then IPAddr.new(source)
      else raise InvalidAddressError, "interface scope source must be an IPAddr or address string"
      end
    end

    def coerce_query(value)
      case value
      when IPAddr then value
      when String then IPAddr.new(value)
      when Integer then IPAddr.new(value, @family)
      else raise InvalidAddressError, "interface scope query must be an IPAddr, address string, or integer"
      end
    end

    def output_zone
      @target.ok? ? @target.canonical_zone : @target.requested_zone
    end

    def same_interface?(expected, actual)
      if expected.interface_index && actual.interface_index
        expected.interface_index == actual.interface_index
      else
        expected.canonical_zone == actual.canonical_zone
      end
    end

    def endpoint_report(role, value, source, input_kind)
      address = address_at(value)
      {
        role: role,
        source: source,
        address: address.to_s,
        zone: address.zone_id,
        input_kind: input_kind,
        resolution: @target.to_h
      }
    end
  end

  # A saved position inside an InterfaceScope. The checkpoint keeps the
  # scope's frozen declaration snapshot, so later publications cannot
  # change its interpretation.
  class InterfaceCheckpoint
    attr_reader :scope, :position, :label

    def initialize(scope, position, label = nil)
      unless position.is_a?(Integer) && position.between?(scope.begin_value, scope.end_value)
        raise ArgumentError, "checkpoint position is outside the scope"
      end
      @scope = scope
      @position = position
      @label = label
    end

    def address
      @scope.address_at(@position)
    end

    def continue
      InterfaceCursor.new(@scope, @position)
    end

    alias resume continue

    def check(value)
      @scope.check(value)
    end

    def member?(value)
      @scope.member?(value)
    end

    def to_h
      {
        label: @label,
        position: @position,
        address: address.to_s,
        scope: @scope.to_h
      }
    end
  end

  # A forward-moving view over the integer addresses from a checkpoint
  # position through the end of its scope.
  class InterfaceCursor
    include Enumerable

    attr_reader :scope, :position

    def initialize(scope, position)
      unless position.is_a?(Integer) && position.between?(scope.begin_value, scope.end_value)
        raise ArgumentError, "cursor position is outside the scope"
      end
      @scope = scope
      @position = position
    end

    def current
      @scope.address_at(@position)
    end

    def next
      return nil if @position >= @scope.end_value
      @position += 1
      current
    end

    def each(&block)
      return enum_for(:each) unless block_given?
      position = @position
      while position <= @scope.end_value
        yield @scope.address_at(position)
        position += 1
      end
    end

    def check(value)
      @scope.check(value)
    end

    def member?(value)
      @scope.member?(value)
    end

    def checkpoint(label = nil)
      @scope.checkpoint(@position, label)
    end

    def to_h
      {
        position: @position,
        current: current.to_s,
        remaining: to_a.map(&:to_s),
        scope: @scope.to_h
      }
    end
  end

  # A small publication book for caller declarations. Each published
  # snapshot is immutable; scopes receive a snapshot rather than reading
  # the current book lazily.
  class InterfaceAliasRegistry
    attr_reader :current, :versions

    def initialize(declarations = {})
      @versions = [InterfaceDeclarations.coerce(declarations)].freeze
      @current = @versions.first
    end

    def publish(declarations)
      snapshot = InterfaceDeclarations.coerce(declarations)
      @versions = (@versions + [snapshot]).freeze
      @current = snapshot
      snapshot
    end

    def version(index)
      @versions.fetch(index)
    end
  end

  def interface_scope(declarations = nil)
    InterfaceScope.new(self, declarations)
  end

  def self.interface_scope(source, declarations = nil)
    InterfaceScope.new(source, declarations)
  end

  alias to_interface_scope interface_scope
  alias to_interface_range interface_scope
  alias interface_range interface_scope
  alias zone_scope interface_scope
  alias to_zone_range interface_scope

  ZoneScope = InterfaceScope
  ZoneRange = InterfaceScope
  InterfaceRange = InterfaceScope
  InterfaceZoneScope = InterfaceScope
end
