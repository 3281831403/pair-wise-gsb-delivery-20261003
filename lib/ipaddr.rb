# frozen_string_literal: true
#
# ipaddr.rb - A class to manipulate an IP address
#
# Copyright (c) 2002 Hajimu UMEMOTO <ume@mahoroba.org>.
# Copyright (c) 2007, 2009, 2012 Akinori MUSHA <knu@iDaemons.org>.
# All rights reserved.
#
# You can redistribute and/or modify it under the same terms as Ruby.
#
# $Id$
#
# Contact:
#   - Akinori MUSHA <knu@iDaemons.org> (current maintainer)
#
# TODO:
#   - scope_id support
#
require 'socket'

# IPAddr provides a set of methods to manipulate an IP address.  Both IPv4 and
# IPv6 are supported.
#
# == Example
#
#   require 'ipaddr'
#
#   ipaddr1 = IPAddr.new "3ffe:505:2::1"
#
#   p ipaddr1                   #=> #<IPAddr: IPv6:3ffe:0505:0002:0000:0000:0000:0000:0001/ffff:ffff:ffff:ffff:ffff:ffff:ffff:ffff>
#
#   p ipaddr1.to_s              #=> "3ffe:505:2::1"
#
#   ipaddr2 = ipaddr1.mask(48)  #=> #<IPAddr: IPv6:3ffe:0505:0002:0000:0000:0000:0000:0000/ffff:ffff:ffff:0000:0000:0000:0000:0000>
#
#   p ipaddr2.to_s              #=> "3ffe:505:2::"
#
#   ipaddr3 = IPAddr.new "192.168.2.0/24"
#
#   p ipaddr3                   #=> #<IPAddr: IPv4:192.168.2.0/255.255.255.0>

class IPAddr
  # The version string
  VERSION = "1.3.1"

  # 32 bit mask for IPv4
  IN4MASK = 0xffffffff
  # 128 bit mask for IPv6
  IN6MASK = 0xffffffffffffffffffffffffffffffff
  # Format string for IPv6
  IN6FORMAT = (["%.4x"] * 8).join(':').freeze

  # Regexp _internally_ used for parsing IPv4 address.
  RE_IPV4ADDRLIKE = %r{
    \A
    \d+ \. \d+ \. \d+ \. \d+
    \z
  }x

  # Regexp _internally_ used for parsing IPv6 address.
  RE_IPV6ADDRLIKE_FULL = %r{
    \A
    (?:
      (?: [\da-f]{1,4} : ){7} [\da-f]{1,4}
    |
      ( (?: [\da-f]{1,4} : ){6} )
      (\d+) \. (\d+) \. (\d+) \. (\d+)
    )
    \z
  }xi

  # Regexp _internally_ used for parsing IPv6 address.
  RE_IPV6ADDRLIKE_COMPRESSED = %r{
    \A
    ( (?: (?: [\da-f]{1,4} : )* [\da-f]{1,4} )? )
    ::
    ( (?:
      ( (?: [\da-f]{1,4} : )* )
      (?:
        [\da-f]{1,4}
      |
        (\d+) \. (\d+) \. (\d+) \. (\d+)
      )
    )? )
    \z
  }xi

  # Generic IPAddr related error. Exceptions raised in this class should
  # inherit from Error.
  class Error < ArgumentError; end

  # Raised when the provided IP address is an invalid address.
  class InvalidAddressError < Error; end

  # Raised when the address family is invalid such as an address with an
  # unsupported family, an address with an inconsistent family, or an address
  # who's family cannot be determined.
  class AddressFamilyError < Error; end

  # Raised when the address is an invalid length.
  class InvalidPrefixError < InvalidAddressError; end

  # A routing declaration used by IPAddr#coverage_report.
  #
  # The +network+ is the address range covered by the declaration.  The
  # +target+ identifies the routing result, +priority+ is compared before the
  # prefix length, and +source+ is kept as-is so callers can trace the
  # declaration back to its origin.  +original+ stores the object supplied to
  # coverage_report, if any.
  class RouteDeclaration
    attr_reader :network, :target, :priority, :source, :name, :id, :original, :index

    def initialize(network = nil, target = nil, priority: 0, source: nil, name: nil,
                   id: nil, original: nil, index: nil, **options)
      if network.is_a?(Hash) && target.nil?
        options = network.merge(options)
        network = nil
      end

      if network.nil?
        network = self.class.value(options, :network, :prefix, :cidr,
                                   :address, :subnet, :range)
      end
      if target.nil?
        target = self.class.value(options, :target, :destination, :action,
                                  :route, :gateway, :value)
      end
      if priority.nil? || priority.to_i.zero?
        option_priority = self.class.value(options, :priority, :precedence,
                                           :weight, :rank)
        priority = option_priority unless option_priority.nil?
      end
      source = self.class.value(options, :source, :origin, :from, :label,
                                :rule) if source.nil?
      name = self.class.value(options, :name, :rule_name) if name.nil?
      id = self.class.value(options, :id, :identifier) if id.nil?
      original = self.class.value(options, :original) if original.nil?

      if network.nil?
        raise InvalidAddressError, "declaration network is missing"
      end

      @network = network.is_a?(IPAddr) ? network.clone : IPAddr.new(network)
      @target = target
      @priority = priority.nil? ? 0 : priority
      @source = source
      @name = name
      @id = id
      @original = original
      @index = index
    end

    def self.from(value, index: nil)
      case value
      when RouteDeclaration
        value
      when Hash
        network = self.value(value, :network, :prefix, :cidr, :address,
                             :subnet, :range)
        target = self.value(value, :target, :destination, :action, :route,
                            :gateway, :value)
        priority = self.value(value, :priority, :precedence, :weight, :rank)
        source = self.value(value, :source, :origin, :from, :label, :rule)
        name = self.value(value, :name, :rule_name)
        id = self.value(value, :id, :identifier)
        new(network, target, priority: priority, source: source,
            name: name, id: id, original: value, index: index)
      when Array
        new(value[0], value[1], priority: value[2], source: value[3],
            name: value[4], id: value[5], original: value, index: index)
      else
        network = self.object_value(value, :network, :prefix, :cidr,
                                    :address, :subnet, :range)
        target = self.object_value(value, :target, :destination, :action,
                                   :route, :gateway, :value)
        priority = self.object_value(value, :priority, :precedence,
                                     :weight, :rank)
        source = self.object_value(value, :source, :origin, :from, :label,
                                   :rule)
        name = self.object_value(value, :name, :rule_name)
        id = self.object_value(value, :id, :identifier)
        if network.nil? && value.respond_to?(:to_range)
          network = value.to_range
        end
        new(network, target, priority: priority, source: source,
            name: name, id: id, original: value, index: index)
      end
    end

    def self.value(hash, *names)
      names.each do |name|
        return hash[name] if hash.key?(name)
        string_name = name.to_s
        return hash[string_name] if hash.key?(string_name)
      end
      nil
    end

    def self.object_value(object, *names)
      names.each do |name|
        return object.public_send(name) if object.respond_to?(name)
      end
      nil
    end

    def prefix
      network.prefix
    end

    def family
      network.family
    end

    def begin_addr
      range.begin
    end

    def end_addr
      range.end
    end

    def range
      network.to_range
    end

    def priority_value
      if priority.is_a?(Numeric)
        priority
      elsif priority.respond_to?(:to_f)
        priority.to_f
      else
        0
      end
    end

    def to_h
      {
        network: network,
        target: target,
        priority: priority,
        source: source,
        name: name,
        id: id,
        index: index,
        original: original
      }
    end

    def [](key)
      hash = to_h
      return hash[key] if hash.key?(key)
      hash[key.to_s.to_sym]
    end

    def inspect
      "#<#{self.class.name}: #{network} target=#{target.inspect} " \
        "priority=#{priority.inspect} source=#{source.inspect}>"
    end
  end

  # One actual-boundary interval in a coverage report.
  #
  # +candidates+ contains the declarations with the highest priority and the
  # longest matching prefix.  If they all have the same target, the segment is
  # resolved and +winners+ contains all declarations that contributed to that
  # target.  Otherwise the segment is a conflict and +target+ is nil.
  class CoverageSegment
    include Comparable

    attr_reader :begin_addr, :end_addr, :state, :candidates, :winners,
                :declarations, :target, :priority, :prefix, :parts

    def initialize(first, last, declarations = [], family = nil)
      first = IPAddr.new(first.to_i, family) unless first.is_a?(IPAddr)
      last = IPAddr.new(last.to_i, family) unless last.is_a?(IPAddr)
      if first.family != last.family
        raise AddressFamilyError, "address family mismatch"
      end
      if first.to_i > last.to_i
        raise ArgumentError, "segment end precedes segment begin"
      end

      @begin_addr = first
      @end_addr = last
      @range = first..last
      @parts = [self]
      resolve!(declarations, family)
    end

    def family
      begin_addr.family
    end

    def range
      @range
    end

    alias interval range
    alias span range
    alias first_addr begin_addr
    alias last_addr end_addr

    def covered?
      !uncovered?
    end

    def uncovered?
      state == :uncovered
    end

    def resolved?
      state == :resolved
    end

    def conflict?
      state == :conflict
    end

    alias ambiguous? conflict?
    alias unresolved? conflict?
    alias has_conflict? conflict?

    def effective
      target
    end

    alias selected_target effective
    alias winning_target effective

    def selected
      winners.first
    end

    alias winner selected
    alias effective_declaration selected
    alias selected_declaration selected

    def selected_original
      declaration = selected
      declaration && declaration.original
    end

    def candidate_declarations
      candidates
    end

    def effective_declarations
      winners
    end

    alias rules declarations
    alias rule_declarations declarations

    def sources
      declarations.map(&:source)
    end

    alias candidate_sources sources
    alias declaration_sources sources

    def source
      selected && selected.source
    end

    def originals
      declarations.map(&:original)
    end

    alias source_declarations originals

    def candidates_only?
      conflict?
    end

    def reason
      case state
      when :uncovered
        "no declaration covers this range"
      when :conflict
        "conflict among candidates: #{sources.map(&:inspect).join(', ')}"
      else
        declaration = selected
        "resolved by #{declaration.source.inspect} " \
          "(priority #{declaration.priority.inspect}, prefix #{declaration.prefix})"
      end
    end

    alias explanation reason

    def mergeable_with?(other)
      return false unless other.is_a?(CoverageSegment)
      return false unless family == other.family
      return false unless end_addr.to_i + 1 == other.begin_addr.to_i
      return false unless state == other.state
      return true if uncovered?
      return false if conflict?

      same_target?(target, other.target)
    end

    def merge_with(other)
      unless mergeable_with?(other)
        raise ArgumentError, "segments cannot be merged"
      end

      merged = self.class.allocate
      merged.send(:initialize_merged, begin_addr, other.end_addr,
                  parts + other.parts, state, candidates + other.candidates,
                  winners + other.winners, target, priority, prefix)
      merged
    end

    def <=>(other)
      return nil unless other.is_a?(CoverageSegment)
      begin_addr <=> other.begin_addr
    end

    def to_h
      {
        begin_addr: begin_addr,
        end_addr: end_addr,
        range: range,
        state: state,
        reason: reason,
        target: target,
        effective: target,
        selected: selected,
        winner: selected,
        candidates: candidates,
        declarations: declarations,
        rules: declarations,
        winners: winners,
        sources: sources,
        conflict: conflict?,
        ambiguous: conflict?,
        uncovered: uncovered?,
        resolved: resolved?,
        covered: covered?,
        priority: priority,
        prefix: prefix,
        parts: parts
      }
    end

    def [](key)
      hash = to_h
      return hash[key] if hash.key?(key)
      hash[key.to_s.to_sym]
    end

    def inspect
      "#<#{self.class.name}: #{range} #{state} target=#{target.inspect} " \
        "candidates=#{candidates.map(&:source).inspect}>"
    end

    protected

    def initialize_merged(first, last, parts, state, candidates, winners,
                          target, priority, prefix)
      @begin_addr = first
      @end_addr = last
      @range = first..last
      @parts = parts
      @state = state
      @candidates = stable_declarations(candidates).uniq
      @winners = stable_declarations(winners).uniq
      @declarations = state == :conflict ? @candidates : @winners
      @target = target
      @priority = priority
      @prefix = prefix
    end

    private

    def resolve!(declarations, family)
      if family && declarations.any? { |declaration| declaration.family != family }
        raise AddressFamilyError, "address family mismatch"
      end

      @candidates = rank(declarations)
      if @candidates.empty?
        @winners = []
        @declarations = []
        @target = nil
        @priority = nil
        @prefix = nil
        @state = :uncovered
        return
      end

      @priority = @candidates.first.priority
      @prefix = @candidates.first.prefix
      @winners = same_targets?(@candidates) ? @candidates : []
      @declarations = @winners.empty? ? @candidates : @winners
      @target = @winners.empty? ? nil : @winners.first.target
      @state = @winners.empty? ? :conflict : :resolved
    end

    def rank(declarations)
      return [] if declarations.empty?

      max_priority = declarations.map(&:priority_value).max
      priority_winners = declarations.select do |declaration|
        declaration.priority_value == max_priority
      end
      max_prefix = priority_winners.map(&:prefix).max
      contenders = priority_winners.select do |declaration|
        declaration.prefix == max_prefix
      end
      stable_declarations(contenders)
    end

    def stable_declarations(declarations)
      declarations.sort_by do |declaration|
        [
          declaration.source.to_s,
          declaration.name.to_s,
          declaration.id.to_s,
          declaration.network.to_s,
          declaration.target.to_s,
          declaration.original.object_id
        ]
      end
    end

    def same_targets?(declarations)
      declarations.all? do |declaration|
        same_target?(declarations.first.target, declaration.target)
      end
    end

    def same_target?(left, right)
      left == right
    rescue
      false
    end
  end

  # The read-only result of IPAddr#coverage_report.
  class CoverageReport
    include Enumerable
    include Comparable

    attr_reader :range, :declarations, :segments, :unmerged_segments

    def initialize(range, declarations, merge: false)
      @range, @first_addr, @last_addr =
        self.class.normalize_range(range)
      @merge = merge
      @source_declarations, @declarations =
        self.class.normalize_declarations(declarations)
      @unmerged_segments = build_segments
      @segments = @merge ? merge_segments(@unmerged_segments) : @unmerged_segments
    end

    def self.normalize_range(range)
      case range
      when IPAddr
        network_range = range.to_range
        first = IPAddr.new(network_range.begin.to_i, range.family)
        last = IPAddr.new(network_range.end.to_i, range.family)
      when Range
        first = normalize_endpoint(range.begin)
        last = normalize_endpoint(range.end)
        if first.family != last.family
          raise AddressFamilyError, "address family mismatch"
        end
        last = last - 1 if range.exclude_end?
      else
        if range.respond_to?(:to_range)
          first = normalize_endpoint(range.to_range.begin)
          last = normalize_endpoint(range.to_range.end)
        else
          ipaddr = IPAddr.new(range)
          network_range = ipaddr.to_range
          first = IPAddr.new(network_range.begin.to_i, ipaddr.family)
          last = IPAddr.new(network_range.end.to_i, ipaddr.family)
        end
      end

      if first.to_i > last.to_i
        raise ArgumentError, "range end precedes range begin"
      end

      [first..last, first, last]
    end

    def self.normalize_endpoint(value)
      if value.is_a?(IPAddr)
        IPAddr.new(value.to_i, value.family)
      else
        IPAddr.new(value)
      end
    end

    def self.normalize_declarations(declarations)
      unless declarations
        return [[], []]
      end

      list = if declarations.is_a?(Array)
               declarations
             elsif !declarations.is_a?(Hash) &&
                   !declarations.is_a?(RouteDeclaration) &&
                   declarations.respond_to?(:to_a)
               declarations.to_a
             else
               [declarations]
             end

      originals = []
      normalized = list.each_with_index.map do |declaration, index|
        original = declaration.is_a?(RouteDeclaration) ?
          declaration.original : declaration
        originals << (original || declaration)
        RouteDeclaration.from(declaration, index: index)
      end

      [originals, normalized]
    end

    def family
      @first_addr.family
    end

    def begin_addr
      @first_addr
    end

    def end_addr
      @last_addr
    end

    alias first_addr begin_addr
    alias last_addr end_addr

    def each(&block)
      segments.each(&block)
    end

    def to_ary
      segments
    end

    def size
      segments.size
    end

    alias length size

    def empty?
      segments.empty?
    end

    def [](key)
      if key.is_a?(Integer)
        segments[key]
      else
        hash = to_h
        return hash[key] if hash.key?(key)
        hash[key.to_s.to_sym]
      end
    end

    def at(address)
      address = self.class.normalize_endpoint(address)
      unmerged_segments.find do |segment|
        segment.begin_addr.to_i <= address.to_i &&
          segment.end_addr.to_i >= address.to_i
      end
    end

    alias for at
    alias lookup at

    def declarations_for(address)
      segment = at(address)
      segment ? segment.declarations : []
    end

    def uncovered?
      unmerged_segments.any?(&:uncovered?)
    end

    def conflict?
      conflicts.any?
    end

    alias conflicts? conflict?
    alias has_conflicts? conflict?

    def conflicts
      unmerged_segments.select(&:conflict?)
    end

    alias ambiguous conflicts
    alias conflict_segments conflicts

    def uncovered
      unmerged_segments.select(&:uncovered?)
    end

    alias uncovered_segments uncovered

    def winners
      unmerged_segments.map(&:winners).flatten.uniq
    end

    def rules
      declarations
    end

    alias ranges segments
    alias entries segments
    alias effective_segments segments
    alias effective_ranges segments

    def source_declarations
      @source_declarations
    end

    alias originals source_declarations
    alias input_declarations source_declarations

    def sources
      declarations.map(&:source)
    end

    alias declaration_sources sources

    def merged?
      @segments != @unmerged_segments
    end

    alias unmerged unmerged_segments

    def to_h
      {
        range: range,
        begin_addr: begin_addr,
        end_addr: end_addr,
        segments: segments,
        unmerged_segments: unmerged_segments,
        declarations: declarations,
        rules: declarations,
        source_declarations: source_declarations,
        conflicts: conflicts,
        conflict: conflict?,
        uncovered: uncovered,
        covered: !uncovered?,
        merged: merged?
      }
    end

    def inspect
      "#<#{self.class.name}: #{range} segments=#{segments.size}>"
    end

    private

    def build_segments
      first = begin_addr.to_i
      last = end_addr.to_i
      boundaries = [first, last + 1]

      declarations.each do |declaration|
        declaration_range = declaration.range
        declaration_first = declaration_range.begin.to_i
        declaration_last = declaration_range.end.to_i
        if declaration.family != family
          raise AddressFamilyError, "address family mismatch"
        end
        next if declaration_last < first || declaration_first > last

        boundaries << [declaration_first, first].max
        boundaries << [declaration_last + 1, last + 1].min
      end

      boundaries.sort!
      boundaries.uniq!

      segments = []
      (boundaries.length - 1).times do |index|
        segment_first = boundaries[index]
        segment_last = boundaries[index + 1] - 1
        next if segment_first > segment_last

        covering = declarations.select do |declaration|
          declaration_range = declaration.range
          declaration_range.begin.to_i <= segment_first &&
            declaration_range.end.to_i >= segment_last
        end
        segments << CoverageSegment.new(
          IPAddr.new(segment_first, family),
          IPAddr.new(segment_last, family),
          covering,
          family
        )
      end
      segments
    end

    def merge_segments(segments)
      segments.each_with_object([]) do |segment, merged|
        if merged.last && merged.last.mergeable_with?(segment)
          merged[-1] = merged.last.merge_with(segment)
        else
          merged << segment
        end
      end
    end
  end

  Declaration = RouteDeclaration
  CoverageDeclaration = RouteDeclaration
  CoverageRange = CoverageSegment
  Segment = CoverageSegment
  RouteCoverage = CoverageReport
  RouteCoverageReport = CoverageReport

  # Returns the address family of this IP address.
  attr_reader :family

  # Creates a new ipaddr containing the given network byte ordered
  # string form of an IP address.
  def self.new_ntoh(addr)
    return new(ntop(addr))
  end

  # Convert a network byte ordered string form of an IP address into
  # human readable form.
  # It expects the string to be encoded in Encoding::ASCII_8BIT (BINARY).
  def self.ntop(addr)
    if addr.is_a?(String) && addr.encoding != Encoding::BINARY
      raise InvalidAddressError, "invalid encoding (given #{addr.encoding}, expected BINARY)"
    end

    case addr.bytesize
    when 4
      addr.unpack('C4').join('.')
    when 16
      IN6FORMAT % addr.unpack('n8')
    else
      raise AddressFamilyError, "unsupported address family"
    end
  end

  # Returns the netmask in string format for the given prefix length and
  # address family.
  #
  #   IPAddr.netmask(24, Socket::AF_INET)  # => "255.255.255.0"
  #   IPAddr.netmask(64, Socket::AF_INET6) # => "ffff:ffff:ffff:ffff:0000:0000:0000:0000"
  #
  # +prefix+ must be an Integer in the range 0..32 for IPv4 or 0..128 for IPv6.
  # +family+ must be specified as either Socket::AF_INET (IPv4) or
  # Socket::AF_INET6 (IPv6), although it is a positional argument with a
  # default value of Socket::AF_UNSPEC.
  def self.netmask(prefix, family = Socket::AF_UNSPEC)
    unless prefix.is_a?(Integer)
      raise InvalidPrefixError, "prefix must be an integer"
    end

    new(0, family).mask(prefix).netmask
  end

  # Returns a new ipaddr built by bitwise AND.
  def &(other)
    return self.clone.set(@addr & coerce_other(other).to_i)
  end

  # Returns a new ipaddr built by bitwise OR.
  def |(other)
    return self.clone.set(@addr | coerce_other(other).to_i)
  end

  # Returns a new ipaddr built by bitwise right-shift.
  def >>(num)
    return self.clone.set(@addr >> num)
  end

  # Returns a new ipaddr built by bitwise left shift.
  def <<(num)
    return self.clone.set(addr_mask(@addr << num))
  end

  # Returns a new ipaddr built by bitwise negation.
  def ~
    return self.clone.set(addr_mask(~@addr))
  end

  # Returns a new ipaddr greater than the original address by offset
  def +(offset)
    self.clone.set(@addr + offset, @family)
  end

  # Returns a new ipaddr less than the original address by offset
  def -(offset)
    self.clone.set(@addr - offset, @family)
  end

  # Returns true if two ipaddrs are equal.
  def ==(other)
    if other.nil?
      return false
    end

    other = coerce_other(other)
  rescue
    false
  else
    @family == other.family && @addr == other.to_i
  end

  # Returns a new ipaddr built by masking IP address with the given
  # prefixlen/netmask. (e.g. 8, 64, "255.255.255.0", etc.)
  def mask(prefixlen)
    return self.clone.mask!(prefixlen)
  end

  # Returns true if the given ipaddr is in the range.
  #
  # e.g.:
  #   require 'ipaddr'
  #   net1 = IPAddr.new("192.168.2.0/24")
  #   net2 = IPAddr.new("192.168.2.100")
  #   net3 = IPAddr.new("192.168.3.0")
  #   net4 = IPAddr.new("192.168.2.0/16")
  #   p net1.include?(net2)     #=> true
  #   p net1.include?(net3)     #=> false
  #   p net1.include?(net4)     #=> false
  #   p net4.include?(net1)     #=> true
  def include?(other)
    other = coerce_other(other)
    return false unless other.family == family
    begin_addr <= other.begin_addr && end_addr >= other.end_addr
  end
  alias === include?

  # Returns a read-only IPAddr::CoverageReport for the declarations that
  # overlap this network's range.
  #
  # Declarations may be IPAddr::RouteDeclaration objects, hashes, arrays, or
  # objects with network/target/priority/source accessors.  For a hash, keys
  # may be symbols or strings.  A declaration's +network+ (also accepted as
  # +prefix+, +cidr+, +address+, +subnet+, or +range+) is required; +target+,
  # +priority+, +source+, +name+, and +id+ are optional.
  #
  # Selection uses the highest priority first, then the longest matching
  # prefix.  If the remaining declarations have different targets, the
  # segment is a conflict and all of them are exposed as candidates.  If they
  # have the same target, every declaration remains in +winners+ so distinct
  # sources with the same name are not collapsed.
  #
  # By default the report keeps the exact effective boundaries.  Pass
  # <tt>merge: true</tt> to coalesce adjacent resolved segments with the same
  # target.  This only changes presentation: +unmerged_segments+ and
  # +declarations+ retain the original rule facts.
  #
  #   declarations = [
  #     {network: "192.0.2.0/24", target: :default, source: "base"},
  #     {network: "192.0.2.128/25", target: :left, source: "rule-a"},
  #     {network: "192.0.2.128/25", target: :right, source: "rule-b"},
  #   ]
  #   report = IPAddr.new("192.0.2.0/24").coverage_report(declarations)
  #   report.segments[0].target   #=> :default
  #   report.segments[1].conflict? #=> true
  #
  # The report neither installs nor mutates routing state.
  def coverage_report(declarations = nil, options = nil, merge: nil, **keywords)
    merge = merge_option(options, merge, keywords)
    CoverageReport.new(self, declarations, merge: merge)
  end

  alias route_coverage coverage_report
  alias route_report coverage_report
  alias coverage coverage_report
  alias coverage_ranges coverage_report
  alias route_coverage_report coverage_report

  class << self
    def coverage_report(range, declarations = nil, options = nil, merge: nil, **keywords)
      merge = merge_option(options, merge, keywords)
      CoverageReport.new(range, declarations, merge: merge)
    end

    alias route_coverage coverage_report
    alias route_report coverage_report
    alias coverage coverage_report
    alias coverage_ranges coverage_report
    alias route_coverage_report coverage_report

    private

    def merge_option(options, merge, keywords)
      if merge.nil?
        merge = if options.is_a?(Hash)
                  options[:merge] || options["merge"] ||
                    options[:merge_ranges] || options["merge_ranges"] ||
                    options[:merge_adjacent] || options["merge_adjacent"] ||
                    options[:coalesce] || options["coalesce"]
                elsif options == true || options == false
                  options
                end
      end
      if merge.nil?
        merge = keywords[:merge] || keywords[:merge_ranges] ||
          keywords[:merge_adjacent] || keywords[:coalesce]
      end
      !!merge
    end
  end

  private

  def merge_option(options, merge, keywords)
    self.class.send(:merge_option, options, merge, keywords)
  end

  public

  # Returns the integer representation of the ipaddr.
  def to_i
    return @addr
  end

  # Returns a string containing the binary representation of the
  # IP address value, right adjusted to the address size (32 bits
  # for IPv4, 128 bits for IPv6), regardless of the prefix length.
  #
  # e.g.:
  #   require 'ipaddr'
  #   p IPAddr.new("192.168.1.1").to_bits
  #   #=> "11000000101010000000000100000001"
  #   p IPAddr.new("3ffe:505:2::1").to_bits
  #   #=> "00111111111111100000010100000101" \
  #   #   "00000000000000100000000000000000" \
  #   #   "00000000000000000000000000000000" \
  #   #   "00000000000000000000000000000001"
  def to_bits
    case @family
    when Socket::AF_INET
      @addr.to_s(2).rjust(32, '0')
    when Socket::AF_INET6
      @addr.to_s(2).rjust(128, '0')
    else
      raise AddressFamilyError, "unsupported address family"
    end
  end

  # Returns a string containing the hexadecimal representation of the
  # IP address value, right adjusted to the address size.
  #
  # e.g.:
  #   require 'ipaddr'
  #   p IPAddr.new("192.168.1.1").to_hex   #=> "c0a80101"
  #   p IPAddr.new("3ffe:505:2::1").to_hex #=> "3ffe0505000200000000000000000001"
  def to_hex
    case @family
    when Socket::AF_INET
      @addr.to_s(16).rjust(8, '0')
    when Socket::AF_INET6
      @addr.to_s(16).rjust(32, '0')
    else
      raise AddressFamilyError, "unsupported address family"
    end
  end

  # Returns a string containing the IP address representation.
  def to_s
    str = _to_string(@addr)
    return str if ipv4?

    str.gsub!(/\b0{1,3}([\da-f]+)\b/i, '\1')
    loop do
      break if str.sub!(/\A0:0:0:0:0:0:0:0\z/, '::')
      break if str.sub!(/\b0:0:0:0:0:0:0\b/, ':')
      break if str.sub!(/\b0:0:0:0:0:0\b/, ':')
      break if str.sub!(/\b0:0:0:0:0\b/, ':')
      break if str.sub!(/\b0:0:0:0\b/, ':')
      break if str.sub!(/\b0:0:0\b/, ':')
      break if str.sub!(/\b0:0\b/, ':')
      break
    end
    str.sub!(/:{3,}/, '::')

    if /\A::(ffff:)?([\da-f]{1,4}):([\da-f]{1,4})\z/i =~ str
      str = sprintf('::%s%d.%d.%d.%d', $1, $2.hex / 256, $2.hex % 256, $3.hex / 256, $3.hex % 256)
    end

    str << @zone_id if @zone_id
    str
  end

  # Returns a string containing the IP address representation in
  # canonical form.
  def to_string
    str = _to_string(@addr)

    if @family == Socket::AF_INET6
      str << zone_id.to_s
    end

    return str
  end

  # Returns a string containing the IP address representation with prefix.
  def as_json(*)
    if ipv4? && prefix == 32
      to_s
    elsif ipv6? && prefix == 128
      to_s
    else
      cidr
    end
  end

  # Returns a json string containing the IP address representation.
  def to_json(*a)
    %Q{"#{as_json(*a)}"}
  end

  # Returns a string containing the IP address representation in
  # cidr notation
  def cidr
    "#{to_s}/#{prefix}"
  end

  # Returns a network byte ordered string form of the IP address.
  def hton
    case @family
    when Socket::AF_INET, Socket::AF_INET6
      value = to_hex
      return [value].pack("H#{value.length}")
    else
      raise AddressFamilyError, "unsupported address family"
    end
  end

  # Returns true if the ipaddr is an IPv4 address.
  def ipv4?
    return @family == Socket::AF_INET
  end

  # Returns true if the ipaddr is an IPv6 address.
  def ipv6?
    return @family == Socket::AF_INET6
  end

  # Returns true if the ipaddr is a loopback address.
  # Loopback IPv4 addresses in the IPv4-mapped IPv6
  # address range are also considered as loopback addresses.
  def loopback?
    case @family
    when Socket::AF_INET
      (@addr & 0xff000000 == 0x7f000000) && prefix >= 8 # 127.0.0.1/8
    when Socket::AF_INET6
      @addr == 1 || # ::1
        (@addr >> 32 == 0xffff && (
          (@addr & 0xff000000 == 0x7f000000) && prefix >= 104 # ::ffff:127.0.0.0/104 (127.0.0.1/8)
        ))
    else
      raise AddressFamilyError, "unsupported address family"
    end
  end

  # Returns true if the ipaddr is a private address.  IPv4 addresses
  # in 10.0.0.0/8, 172.16.0.0/12 and 192.168.0.0/16 as defined in RFC
  # 1918 and IPv6 Unique Local Addresses in fc00::/7 as defined in RFC
  # 4193 are considered private. Private IPv4 addresses in the
  # IPv4-mapped IPv6 address range are also considered private.
  def private?
    case @family
    when Socket::AF_INET
      (@addr & 0xff000000 == 0x0a000000) && prefix >= 8 ||    # 10.0.0.0/8
        (@addr & 0xfff00000 == 0xac100000) && prefix >= 12 || # 172.16.0.0/12
        (@addr & 0xffff0000 == 0xc0a80000) && prefix >= 16    # 192.168.0.0/16
    when Socket::AF_INET6
      (@addr & 0xfe00_0000_0000_0000_0000_0000_0000_0000 == 0xfc00_0000_0000_0000_0000_0000_0000_0000) && prefix >= 7 || # fc00::/7
        (@addr >> 32 == 0xffff && (
          (@addr & 0xff000000 == 0x0a000000) && prefix >= 104 || # ::ffff:10.0.0.0/104 (10.0.0.0/8)
          (@addr & 0xfff00000 == 0xac100000) && prefix >= 108 || # ::ffff:172.16.0.0/108 (172.16.0.0/12)
          (@addr & 0xffff0000 == 0xc0a80000) && prefix >= 112    # ::ffff:192.168.0.0/112 (192.168.0.0/16)
        ))
    else
      raise AddressFamilyError, "unsupported address family"
    end
  end

  # Returns true if the ipaddr is a link-local unicast address.  IPv4
  # addresses in 169.254.0.0/16 reserved by RFC 3927 and link-local
  # IPv6 Unicast Addresses in fe80::/10 reserved by RFC 4291 are
  # considered link-local. Link-local IPv4 addresses in the
  # IPv4-mapped IPv6 address range are also considered link-local.
  def link_local?
    case @family
    when Socket::AF_INET
      (@addr & 0xffff0000 == 0xa9fe0000) && prefix >= 16 # 169.254.0.0/16
    when Socket::AF_INET6
      (@addr & 0xffc0_0000_0000_0000_0000_0000_0000_0000 == 0xfe80_0000_0000_0000_0000_0000_0000_0000) && prefix >= 10 || # fe80::/10
        (@addr >> 32 == 0xffff && (
          (@addr & 0xffff0000 == 0xa9fe0000) && prefix >= 112 # ::ffff:169.254.0.0/112 (169.254.0.0/16)
        ))
    else
      raise AddressFamilyError, "unsupported address family"
    end
  end

  alias link_local_unicast? link_local?

  # Returns true if the ipaddr is an unspecified address.  The IPv4
  # address 0.0.0.0 and the IPv6 address :: are unspecified.  Unspecified
  # IPv4 addresses in the IPv4-mapped IPv6 address range are also
  # considered unspecified.
  def unspecified?
    case @family
    when Socket::AF_INET
      @addr == 0 && prefix == 32 # 0.0.0.0
    when Socket::AF_INET6
      @addr == 0 && prefix == 128 || # ::
        (@addr >> 32 == 0xffff && (@addr & IN4MASK) == 0) && prefix == 128 # ::ffff:0.0.0.0
    else
      raise AddressFamilyError, "unsupported address family"
    end
  end

  # Returns true if the ipaddr is a multicast address. IPv4
  # addresses in 224.0.0.0/4 and IPv6 multicast addresses
  # in ff00::/8 are considered multicast. Multicast IPv4 addresses in the
  # IPv4-mapped IPv6 address range are also considered multicast.
  def multicast?
    case @family
    when Socket::AF_INET
      (@addr & 0xf0000000 == 0xe0000000) && prefix >= 4 # 224.0.0.0/4
    when Socket::AF_INET6
      (@addr & 0xff00_0000_0000_0000_0000_0000_0000_0000 == 0xff00_0000_0000_0000_0000_0000_0000_0000) && prefix >= 8 || # ff00::/8
        (@addr >> 32 == 0xffff &&
          (@addr & 0xf0000000 == 0xe0000000) && prefix >= 100 # ::ffff:224.0.0.0/100 (224.0.0.0/4)
        )
    else
      raise AddressFamilyError, "unsupported address family"
    end
  end

  # Returns true if the ipaddr is a link-local multicast address. IPv4
  # addresses in 224.0.0.0/24 and link-local IPv6 Multicast Addresses in ff02::/16
  # are considered link-local multicast. Link-local multicast IPv4 addresses in the
  # IPv4-mapped IPv6 address range are also considered link-local multicast.
  def link_local_multicast?
    case @family
    when Socket::AF_INET
      (@addr & 0xffffff00 == 0xe0000000) && prefix >= 24 # 224.0.0.0/24 Local Network Control Block
    when Socket::AF_INET6
      (@addr & 0xffff_0000_0000_0000_0000_0000_0000_0000 == 0xff02_0000_0000_0000_0000_0000_0000_0000) && prefix >= 16 || # ff02::/16
        (@addr >> 32 == 0xffff && (
          (@addr & 0xffffff00 == 0xe0000000) && prefix >= 120 # ::ffff:224.0.0.0/120 (224.0.0.0/24)
        ))
    else
      raise AddressFamilyError, "unsupported address family"
    end
  end

  # Returns true if the ipaddr is an IPv4-mapped IPv6 address.
  def ipv4_mapped?
    return ipv6? && (@addr >> 32) == 0xffff
  end

  # Returns true if the ipaddr is an IPv4-compatible IPv6 address.
  def ipv4_compat?
    warn "IPAddr\##{__callee__} is obsolete", uplevel: 1 if $VERBOSE
    _ipv4_compat?
  end

  def _ipv4_compat?             # :nodoc:
    if !ipv6? || (@addr >> 32) != 0
      return false
    end
    a = (@addr & IN4MASK)
    return a != 0 && a != 1
  end

  private :_ipv4_compat?

  # Returns a new ipaddr built by converting the native IPv4 address
  # into an IPv4-mapped IPv6 address.
  def ipv4_mapped
    if !ipv4?
      raise InvalidAddressError, "not an IPv4 address: #{to_s}"
    end
    clone = self.clone.set(@addr | 0xffff00000000, Socket::AF_INET6)
    clone.instance_variable_set(:@mask_addr, @mask_addr | 0xffffffffffffffffffffffff00000000)
    clone
  end

  # Returns a new ipaddr built by converting the native IPv4 address
  # into an IPv4-compatible IPv6 address.
  def ipv4_compat
    warn "IPAddr\##{__callee__} is obsolete", uplevel: 1 if $VERBOSE
    if !ipv4?
      raise InvalidAddressError, "not an IPv4 address: #{to_s}"
    end
    clone = self.clone.set(@addr, Socket::AF_INET6)
    clone.instance_variable_set(:@mask_addr, @mask_addr | 0xffffffffffffffffffffffff00000000)
    clone
  end

  # Returns a new ipaddr built by converting the IPv6 address into a
  # native IPv4 address.  If the IP address is not an IPv4-mapped or
  # IPv4-compatible IPv6 address, returns self.
  def native
    if !ipv4_mapped? && !_ipv4_compat?
      return self
    end
    return self.clone.set(@addr & IN4MASK, Socket::AF_INET)
  end

  # Returns a string for DNS reverse lookup.  It returns a string in
  # RFC3172 form for an IPv6 address.
  def reverse
    case @family
    when Socket::AF_INET
      return _reverse + ".in-addr.arpa"
    when Socket::AF_INET6
      return ip6_arpa
    else
      raise AddressFamilyError, "unsupported address family"
    end
  end

  # Returns a string for DNS reverse lookup compatible with RFC3172.
  def ip6_arpa
    if !ipv6?
      raise InvalidAddressError, "not an IPv6 address: #{to_s}"
    end
    return _reverse + ".ip6.arpa"
  end

  # Returns a string for DNS reverse lookup compatible with RFC1886.
  def ip6_int
    if !ipv6?
      raise InvalidAddressError, "not an IPv6 address: #{to_s}"
    end
    return _reverse + ".ip6.int"
  end

  # Returns the successor to the ipaddr.
  def succ
    return self.clone.set(@addr + 1, @family)
  end

  # Compares the ipaddr with another.
  def <=>(other)
    other = coerce_other(other)
  rescue
    nil
  else
    @addr <=> other.to_i if other.family == @family
  end
  include Comparable

  # Checks equality used by Hash.
  def eql?(other)
    return self.class == other.class && self.hash == other.hash && self == other
  end

  # Returns a hash value used by Hash, Set, and Array classes
  def hash
    return ([@addr, @mask_addr, @zone_id].hash << 1) | (ipv4? ? 0 : 1)
  end

  # Creates a Range object for the network address.
  def to_range
    self.class.new(begin_addr, @family)..self.class.new(end_addr, @family)
  end

  # Returns the prefix length in bits for the ipaddr.
  def prefix
    case @family
    when Socket::AF_INET
      n = IN4MASK ^ @mask_addr
      i = 32
    when Socket::AF_INET6
      n = IN6MASK ^ @mask_addr
      i = 128
    else
      raise AddressFamilyError, "unsupported address family"
    end
    while n.positive?
      n >>= 1
      i -= 1
    end
    i
  end

  # Sets the prefix length in bits
  def prefix=(prefix)
    case prefix
    when Integer
      mask!(prefix)
    else
      raise InvalidPrefixError, "prefix must be an integer"
    end
  end

  # Returns a string containing a human-readable representation of the
  # ipaddr. ("#<IPAddr: family:address/mask>")
  def inspect
    case @family
    when Socket::AF_INET
      af = "IPv4"
    when Socket::AF_INET6
      af = "IPv6"
      zone_id = @zone_id.to_s
    else
      raise AddressFamilyError, "unsupported address family"
    end
    return sprintf("#<%s: %s:%s%s/%s>", self.class.name,
                   af, _to_string(@addr), zone_id, _to_string(@mask_addr))
  end

  # Returns the netmask in string format e.g. 255.255.0.0
  def netmask
    _to_string(@mask_addr)
  end

  # Returns the wildcard mask in string format e.g. 0.0.255.255
  def wildcard_mask
    case @family
    when Socket::AF_INET
      mask = IN4MASK ^ @mask_addr
    when Socket::AF_INET6
      mask = IN6MASK ^ @mask_addr
    else
      raise AddressFamilyError, "unsupported address family"
    end

    _to_string(mask)
  end

  # Returns the IPv6 zone identifier, if present.
  # Raises InvalidAddressError if not an IPv6 address.
  def zone_id
    if @family == Socket::AF_INET6
      @zone_id
    else
      raise InvalidAddressError, "not an IPv6 address"
    end
  end

  # Returns the IPv6 zone identifier, if present.
  # Raises InvalidAddressError if not an IPv6 address.
  def zone_id=(zid)
    if @family == Socket::AF_INET6
      case zid
      when nil, /\A%[-0-9A-Za-z._~]+\z/
        @zone_id = zid
      else
        raise InvalidAddressError, "invalid zone identifier for address"
      end
    else
      raise InvalidAddressError, "not an IPv6 address"
    end
  end

  protected
  # :stopdoc:

  def begin_addr
    @addr & @mask_addr
  end

  def end_addr
    case @family
    when Socket::AF_INET
      @addr | (IN4MASK ^ @mask_addr)
    when Socket::AF_INET6
      @addr | (IN6MASK ^ @mask_addr)
    else
      raise AddressFamilyError, "unsupported address family"
    end
  end
  #:startdoc:

  # Set +@addr+, the internal stored ip address, to given +addr+. The
  # parameter +addr+ is validated using the first +family+ member,
  # which is +Socket::AF_INET+ or +Socket::AF_INET6+.
  def set(addr, *family)
    case family[0] ? family[0] : @family
    when Socket::AF_INET
      if addr < 0 || addr > IN4MASK
        raise InvalidAddressError, "invalid address: #{addr}"
      end
    when Socket::AF_INET6
      if addr < 0 || addr > IN6MASK
        raise InvalidAddressError, "invalid address: #{addr}"
      end
    else
      raise AddressFamilyError, "unsupported address family"
    end
    @addr = addr
    if family[0]
      @family = family[0]
      if @family == Socket::AF_INET
        @mask_addr &= IN4MASK
        # zone IDs only exist for IPv6 addresses
        @zone_id = nil
      end
    end
    return self
  end

  # Set current netmask to given mask.
  def mask!(mask)
    case mask
    when String
      case mask
      when /\A(0|[1-9]\d*)\z/
        prefixlen = mask.to_i
      when /\A\d+\z/
        raise InvalidPrefixError, "leading zeros in prefix"
      when %r{/}
        raise InvalidAddressError, "invalid mask #{mask}"
      else
        m = IPAddr.new(mask)
        if m.family != @family
          raise InvalidPrefixError, "address family is not same"
        end
        @mask_addr = m.to_i
        n = @mask_addr ^ m.instance_variable_get(:@mask_addr)
        unless ((n + 1) & n).zero?
          raise InvalidPrefixError, "invalid mask #{mask}"
        end
        @addr &= @mask_addr
        return self
      end
    else
      prefixlen = mask
    end
    case @family
    when Socket::AF_INET
      if prefixlen < 0 || prefixlen > 32
        raise InvalidPrefixError, "invalid length"
      end
      masklen = 32 - prefixlen
      @mask_addr = ((IN4MASK >> masklen) << masklen)
    when Socket::AF_INET6
      if prefixlen < 0 || prefixlen > 128
        raise InvalidPrefixError, "invalid length"
      end
      masklen = 128 - prefixlen
      @mask_addr = ((IN6MASK >> masklen) << masklen)
    else
      raise AddressFamilyError, "unsupported address family"
    end
    @addr = ((@addr >> masklen) << masklen)
    return self
  end

  private

  # Creates a new ipaddr object either from a human readable IP
  # address representation in string, or from a packed in_addr value
  # followed by an address family.
  #
  # In the former case, the following are the valid formats that will
  # be recognized: "address", "address/prefixlen" and "address/mask",
  # where IPv6 address may be enclosed in square brackets (`[' and
  # `]').  If a prefixlen or a mask is specified, it returns a masked
  # IP address.  Although the address family is determined
  # automatically from a specified string, you can specify one
  # explicitly by the optional second argument.
  #
  # Otherwise an IP address is generated from a packed in_addr value
  # and an address family.
  #
  # The IPAddr class defines many methods and operators, and some of
  # those, such as &, |, include? and ==, accept a string, or a packed
  # in_addr value instead of an IPAddr object.
  def initialize(addr = '::', family = Socket::AF_UNSPEC)
    @mask_addr = nil
    if !addr.kind_of?(String)
      case family
      when Socket::AF_INET, Socket::AF_INET6
        set(addr.to_i, family)
        @mask_addr = (family == Socket::AF_INET) ? IN4MASK : IN6MASK
        return
      when Socket::AF_UNSPEC
        raise AddressFamilyError, "address family must be specified"
      else
        raise AddressFamilyError, "unsupported address family: #{family}"
      end
    end
    requested_family = family
    prefix, prefixlen = addr.split('/', 2)
    if prefix =~ /\A\[(.*)\]\z/i
      prefix = $1
      family = Socket::AF_INET6
      bracketed = true
    end
    if prefix =~ /\A(.*)(%[-0-9A-Za-z._~]+)\z/
      prefix = $1
      zone_id = $2
      family = Socket::AF_INET6
    end
    # It seems AI_NUMERICHOST doesn't do the job.
    #Socket.getaddrinfo(left, nil, Socket::AF_INET6, Socket::SOCK_STREAM, nil,
    #                  Socket::AI_NUMERICHOST)
    @addr = @family = nil
    if family == Socket::AF_UNSPEC || family == Socket::AF_INET
      @addr = in_addr(prefix)
      if @addr
        @family = Socket::AF_INET
      end
    end
    if !@addr && (family == Socket::AF_UNSPEC || family == Socket::AF_INET6)
      @addr = in6_addr(prefix)
      @family = Socket::AF_INET6
    end
    @zone_id = zone_id
    if requested_family != Socket::AF_UNSPEC && @family != requested_family
      raise AddressFamilyError, "address family mismatch"
    end
    if prefixlen
      mask!(prefixlen)

      if bracketed
        warn "bracketed IPv6 address with a prefix length is an invalid address " \
             "and will raise IPAddr::InvalidAddressError in a future version: #{addr}",
             uplevel: 1
      end
    else
      @mask_addr = (@family == Socket::AF_INET) ? IN4MASK : IN6MASK
    end
  end

  # :stopdoc:
  def coerce_other(other)
    case other
    when IPAddr
      other
    when String
      self.class.new(other)
    else
      self.class.new(other, @family)
    end
  end

  def in_addr(addr)
    case addr
    when Array
      octets = addr
    else
      RE_IPV4ADDRLIKE.match?(addr) or return nil
      octets = addr.split('.')
    end
    octets.inject(0) { |i, s|
      (n = s.to_i) < 256 or raise InvalidAddressError, "invalid address: #{addr}"
      (s != '0') && s.start_with?('0') and raise InvalidAddressError, "zero-filled number in IPv4 address is ambiguous: #{addr}"
      i << 8 | n
    }
  end

  def in6_addr(left)
    case left
    when RE_IPV6ADDRLIKE_FULL
      if $2
        addr = in_addr($~[2,4])
        left = $1 + ':'
      else
        addr = 0
      end
      right = ''
    when RE_IPV6ADDRLIKE_COMPRESSED
      if $4
        left.count(':') <= ($1.empty? ? 7 : 6) or raise InvalidAddressError, "invalid address: #{left}"
        addr = in_addr($~[4,4])
        left = $1
        right = $3 + '0:0'
      else
        left.count(':') <= ($1.empty? || $2.empty? ? 8 : 7) or
          raise InvalidAddressError, "invalid address: #{left}"
        left = $1
        right = $2
        addr = 0
      end
    else
      raise InvalidAddressError, "invalid address: #{left}"
    end
    l = left.split(':')
    r = right.split(':')
    rest = 8 - l.size - r.size
    (l + Array.new(rest, '0') + r).inject(0) { |i, s|
      i << 16 | s.hex
    } | addr
  end

  def addr_mask(addr)
    case @family
    when Socket::AF_INET
      return addr & IN4MASK
    when Socket::AF_INET6
      return addr & IN6MASK
    else
      raise AddressFamilyError, "unsupported address family"
    end
  end

  def _reverse
    case @family
    when Socket::AF_INET
      return (0..3).map { |i|
        (@addr >> (8 * i)) & 0xff
      }.join('.')
    when Socket::AF_INET6
      return to_hex.reverse.chars.join('.')
    else
      raise AddressFamilyError, "unsupported address family"
    end
  end

  def _to_string(addr)
    case @family
    when Socket::AF_INET
      return (0..3).map { |i|
        (addr >> (24 - 8 * i)) & 0xff
      }.join('.')
    when Socket::AF_INET6
      return (("%.32x" % addr).gsub!(/.{4}(?!$)/, '\&:'))
    else
      raise AddressFamilyError, "unsupported address family"
    end
  end

end

unless Socket.const_defined? :AF_INET6
  class Socket < BasicSocket
    # IPv6 protocol family
    AF_INET6 = Object.new.freeze
  end

  class << IPSocket
    private

    def valid_v6?(addr) # :nodoc:
      case addr
      when IPAddr::RE_IPV6ADDRLIKE_FULL
        if $2
          $~[2,4].all? {|i| i.to_i < 256 }
        else
          true
        end
      when IPAddr::RE_IPV6ADDRLIKE_COMPRESSED
        if $4
          addr.count(':') <= 6 && $~[4,4].all? {|i| i.to_i < 256}
        else
          addr.count(':') <= 7
        end
      else
        false
      end
    end

    alias getaddress_orig getaddress

    public

    # Returns a +String+ based representation of a valid DNS hostname,
    # IPv4 or IPv6 address.
    #
    #   IPSocket.getaddress 'localhost'         #=> "::1"
    #   IPSocket.getaddress 'broadcasthost'     #=> "255.255.255.255"
    #   IPSocket.getaddress 'www.ruby-lang.org' #=> "221.186.184.68"
    #   IPSocket.getaddress 'www.ccc.de'        #=> "2a00:1328:e102:ccc0::122"
    def getaddress(s)
      if valid_v6?(s)
        s
      else
        getaddress_orig(s)
      end
    end
  end
end
