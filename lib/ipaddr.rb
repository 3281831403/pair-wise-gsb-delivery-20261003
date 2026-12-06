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

  # Parses an IPv4 or IPv6 reverse lookup domain name and returns the
  # network it covers.  Each label represents one nibble (IPv6) or one
  # octet (IPv4), so the number of labels also determines the prefix.
  #
  #   IPAddr.from_reverse("2.168.192.in-addr.arpa").cidr
  #   #=> "192.168.2.0/24"
  #
  #   IPAddr.from_reverse("0.0.0.0.0.0.0.0.8.b.d.0.1.0.0.2.ip6.arpa").cidr
  #   #=> "2001:db8::/64"
  def self.from_reverse(domain)
    unless domain.is_a?(String)
      raise InvalidAddressError, "reverse lookup domain must be a string"
    end

    name = domain.strip
    name = name[0...-1] if name.end_with?('.')
    labels = name.split('.', -1)
    if labels.empty? || labels.any?(&:empty?)
      raise InvalidAddressError, "invalid reverse lookup domain: #{domain}"
    end

    kind =
      case [labels[-2].to_s.downcase, labels[-1].downcase]
      when ['ip6', 'arpa'], ['ip6', 'int']
        :ipv6
      when ['in-addr', 'arpa']
        :ipv4
      else
        raise InvalidAddressError, "invalid reverse lookup domain: #{domain}"
      end

    address_labels = labels[0...-2]
    case kind
    when :ipv6
      if address_labels.length > 32
        raise InvalidAddressError, "invalid IPv6 reverse lookup domain: #{domain}"
      end
      address_labels.each do |label|
        unless label.match?(/\A[0-9a-f]\z/i)
          raise InvalidAddressError, "invalid IPv6 reverse label: #{label}"
        end
      end
      prefixlen = address_labels.length * 4
      prefix_hex = address_labels.reverse.join.downcase
      full_hex = prefix_hex + ('0' * (32 - prefix_hex.length))
      address = full_hex.scan(/\A(.{4})(.{4})(.{4})(.{4})(.{4})(.{4})(.{4})(.{4})\z/).first.join(':')
      return new(address).mask(prefixlen)
    when :ipv4
      if address_labels.length > 4
        raise InvalidAddressError, "invalid IPv4 reverse lookup domain: #{domain}"
      end
      octets = address_labels.reverse
      octets.each do |label|
        unless label.match?(/\A\d+\z/) && label.to_i < 256
          raise InvalidAddressError, "invalid IPv4 reverse label: #{label}"
        end
      end
      prefixlen = octets.length * 8
      address = (octets + ['0'] * (4 - octets.length)).join('.')
      return new(address).mask(prefixlen)
    end
  end

  class << self
    alias from_reverse_domain from_reverse
    alias parse_reverse from_reverse
    alias reverse_to_network from_reverse

    def from_reverse_list(domains)
      domains.map { |domain| from_reverse(domain) }
    end

    alias parse_reverse_list from_reverse_list
    alias reverse_list_to_networks from_reverse_list

    def reverse_network(value, prefixlen = nil)
      network = value.is_a?(IPAddr) ? value : new(value)
      network.reverse_network(prefixlen)
    end

    def reverse_zones(value, prefixlen = nil)
      network = value.is_a?(IPAddr) ? value : new(value)
      network.reverse_zones(prefixlen)
    end

    alias reverse_subdomain reverse_network
    alias reverse_zone reverse_network
    alias reverse_subdomains reverse_zones
    alias reverse_networks reverse_zones
    alias reverse_coverage reverse_zones

    # Builds a reverse lookup publication plan for one or more networks.
    def reverse_plan(requests, delegations = nil, **options)
      ReversePlan.new(requests, delegations, **options)
    end

    alias reverse_dns_plan reverse_plan
    alias plan_reverse reverse_plan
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

  # Returns the canonical reverse lookup subdomain for this network.
  # Unlike #reverse, which always describes a single host, this method
  # describes the network covered by the prefix.  A label-aligned
  # prefix returns one string.  IPv6 prefixes aligned to a nibble (a
  # multiple of 4 bits) and IPv4 prefixes aligned to an octet (a
  # multiple of 8 bits) satisfy that directly; other prefixes return
  # the exact records from #reverse_zones.
  #
  #   IPAddr.new("2001:db8::/64").reverse_network
  #   #=> "0.0.0.0.0.0.0.0.8.b.d.0.1.0.0.2.ip6.arpa"
  #
  #   IPAddr.new("192.168.2.0/24").reverse_network
  #   #=> "2.168.192.in-addr.arpa"
  def reverse_network(prefixlen = nil)
    network = prefixlen ? mask(prefixlen) : self
    case network.family
    when Socket::AF_INET
      unless network.prefix % 8 == 0
        return network.reverse_zones
      end
      octets = network.prefix / 8
      labels = (0...octets).map { |i|
        (network.to_i >> (24 - i * 8)) & 0xff
      }.reverse
      return (labels + ['in-addr.arpa']).join('.')
    when Socket::AF_INET6
      unless network.prefix % 4 == 0
        return network.reverse_zones
      end
      nibbles = network.prefix / 4
      labels = network.to_hex[0, nibbles].reverse.chars
      return (labels + ['ip6.arpa']).join('.')
    else
      raise AddressFamilyError, "unsupported address family"
    end
  end

  # Returns all canonical reverse lookup records needed to represent
  # this network exactly.  Each record is string-compatible with its
  # subdomain and exposes the actual network coverage through #network
  # and #cidr.  A nibble-aligned IPv6 prefix produces one record; other
  # prefixes are split at label boundaries without enumerating addresses.
  #
  #   IPAddr.new("2001:db8::/62").reverse_zones
  #   #=> four "2001:db8:0:{0..3}::/64" reverse zones
  def reverse_zones(prefixlen = nil)
    network = prefixlen ? mask(prefixlen) : self
    ReversePlan.new([network]).publish
  end

  alias reverse_subdomain reverse_network
  alias reverse_zone reverse_network
  alias reverse_network_name reverse_network
  alias reverse_subdomains reverse_zones
  alias reverse_networks reverse_zones
  alias reverse_network_records reverse_zones
  alias reverse_coverage reverse_zones

  # Builds a reverse lookup publication plan using this network as its
  # only request.
  def reverse_plan(delegations = nil, **options)
    ReversePlan.new([self], delegations, **options)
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
    if addr.kind_of?(String) &&
       (addr.match?(/\.(?:ip6\.(?:arpa|int)|in-addr\.arpa)\.?\z/i) ||
        addr.match?(/\A(?:ip6\.(?:arpa|int)|in-addr\.arpa)\z/i))
      reverse_network = IPAddr.from_reverse(addr)
      if family != Socket::AF_UNSPEC && reverse_network.family != family
        raise AddressFamilyError, "address family mismatch"
      end
      @addr = reverse_network.to_i
      @family = reverse_network.family
      @mask_addr = reverse_network.instance_variable_get(:@mask_addr)
      @zone_id = nil
      return
    end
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

  # A deterministic publication plan for a set of reverse lookup
  # requests and existing delegations.  Requests are normalized as
  # intervals and are never expanded address by address.
  class ReversePlan
    include Enumerable

    class Request < String
      attr_reader :network, :id

      def initialize(network, id = nil)
        @network = network
        @id = (id.nil? ? network.cidr : id.to_s)
        super(@id)
      end

      alias name id
      alias label id
      alias source id

      def prefix
        @network.prefix
      end

      def coverage
        @network
      end

      alias range coverage

      def cidr
        @network.cidr
      end

      def subdomain
        quantum = @network.ipv4? ? 8 : 4
        return nil unless @network.prefix % quantum == 0
        @network.reverse_network
      end

      alias zone subdomain

      def readback
        subdomain && IPAddr.from_reverse(subdomain)
      end

      def to_s
        @id
      end

      def to_h
        { network: @network.cidr, id: @id }
      end

      def inspect
        "#<#{self.class}: #{@network.cidr} #{@id.inspect}>"
      end
    end

    class Delegation
      attr_reader :network, :owner, :id

      def initialize(network, owner = nil, id = nil)
        @network = network
        @owner = owner.nil? ? nil : owner.to_s
        @id = (id.nil? ? @network.cidr : id.to_s)
      end

      alias name owner
      alias group owner
      alias delegated_to owner

      def prefix
        @network.prefix
      end

      def coverage
        @network
      end

      alias range coverage

      def cidr
        @network.cidr
      end

      def subdomain
        quantum = @network.ipv4? ? 8 : 4
        return nil unless @network.prefix % quantum == 0
        @network.reverse_network
      end

      alias zone subdomain

      def readback
        subdomain && IPAddr.from_reverse(subdomain)
      end

      def to_s
        @id
      end

      def to_h
        { network: @network.cidr, owner: @owner, id: @id }
      end

      def inspect
        "#<#{self.class}: #{@network.cidr} #{@owner.inspect}>"
      end
    end

    # A string-compatible record.  Entries compare like their canonical
    # subdomain while also exposing the network, contributing requests,
    # and delegation owner.
    class Entry < String
      attr_reader :network, :subdomain, :sources, :owners, :kind

      def initialize(subdomain, network:, sources: [], owners: [], kind: :publish)
        @subdomain = subdomain.nil? ? nil : subdomain.to_s
        super(@subdomain || network.cidr)
        @network = network
        @sources = sources
        @owners = owners.compact.map(&:to_s).sort
        @kind = kind
      end

      alias name subdomain
      alias zone subdomain
      alias domain subdomain
      alias reverse subdomain
      alias coverage network
      alias actual_coverage network
      alias coverage_range network
      alias range network

      def prefix
        @network.prefix
      end

      def cidr
        @network.cidr
      end

      def family
        @network.family
      end

      def to_i
        @network.to_i
      end

      def [](key)
        return to_h[key] if key.is_a?(Symbol) && to_h.key?(key)
        super
      end

      def source_ids
        @sources.map(&:id).sort
      end

      alias request_ids source_ids
      alias request_labels source_ids

      def requests
        @sources
      end

      def delegated_to
        return nil if @owners.empty?
        @owners.length == 1 ? @owners[0] : @owners
      end

      alias owner delegated_to
      alias covered_by delegated_to
      alias delegation_owner delegated_to

      def action
        delegated? ? :delegated : :publish
      end

      alias status action
      alias type action

      def publish?
        @kind == :publish
      end

      def delegated?
        @kind == :delegation || @kind == :existing_delegation
      end

      def existing?
        delegated?
      end

      def readback
        @subdomain && IPAddr.from_reverse(@subdomain)
      end

      def verified?
        readback && readback.cidr == @network.cidr
      end

      def to_h
        {
          kind: @kind,
          network: @network.cidr,
          subdomain: @subdomain,
          sources: source_ids,
          owners: @owners,
          coverage: @network.cidr,
        }
      end

      alias to_hash to_h

      def inspect
        "#<#{self.class}: #{to_s} #{@network.cidr} sources=#{source_ids.inspect} owners=#{@owners.inspect}>"
      end
    end

    class << self
      def partition(start_addr, end_addr, bits, quantum)
        blocks = []
        cursor = start_addr
        while cursor <= end_addr
          remaining = end_addr - cursor + 1
          alignment = cursor.zero? ? bits : ((cursor & -cursor).bit_length - 1)
          exponent = [remaining.bit_length - 1, alignment, bits].min
          exponent = (exponent / quantum) * quantum
          size = 1 << exponent
          blocks << [cursor, cursor + size - 1]
          cursor += size
        end
        blocks
      end

      def network_from_interval(start_addr, end_addr, bits, family)
        length = end_addr - start_addr + 1
        unless length > 0 && (length & (length - 1)) == 0 && (start_addr % length) == 0
          raise InvalidAddressError, "interval is not a single network: #{start_addr}..#{end_addr}"
        end
        prefixlen = bits - (length.bit_length - 1)
        IPAddr.new(start_addr, family).mask(prefixlen)
      end

      def union(intervals)
        sorted = intervals.sort_by { |start_addr, end_addr| [start_addr, end_addr] }
        merged = []
        sorted.each do |start_addr, end_addr|
          if merged.empty? || start_addr > merged[-1][1] + 1
            merged << [start_addr, end_addr]
          elsif end_addr > merged[-1][1]
            merged[-1][1] = end_addr
          end
        end
        merged
      end

      def subtract(intervals, cuts)
        intervals = union(intervals)
        cuts = union(cuts)
        cuts.each do |cut_start, cut_end|
          intervals = intervals.flat_map { |start_addr, end_addr|
            next [[start_addr, end_addr]] if cut_end < start_addr || cut_start > end_addr
            pieces = []
            pieces << [start_addr, cut_start - 1] if start_addr < cut_start
            pieces << [cut_end + 1, end_addr] if cut_end < end_addr
            pieces
          }
        end
        intervals
      end

      def intersects?(start_addr, end_addr, other_start, other_end)
        start_addr <= other_end && other_start <= end_addr
      end

      def coerce_network(value, context = 'network')
        if value.nil?
          raise InvalidAddressError, "invalid #{context}: missing network"
        end
        case value
        when IPAddr
          value.mask(value.prefix)
        when String
          name = value.strip
          if name.match?(/\.(?:ip6\.(?:arpa|int)|in-addr\.arpa)\z/i)
            IPAddr.from_reverse(name)
          else
            IPAddr.new(name)
          end
        else
          IPAddr.new(value)
        end
      rescue IPAddr::Error => error
        raise error.class, "invalid #{context}: #{error.message}"
      end

      def network_hash?(value)
        value.is_a?(Hash) &&
          (%i[network ipaddr cidr range address].any? { |key| value.key?(key) } ||
           (value[:prefix].is_a?(String) && value[:prefix].include?('/')))
      end

      def request_items(value)
        case value
        when nil
          []
        when Request
          [value]
        when Hash
          if network_hash?(value)
            [value]
          else
            value.map { |network, id| [network, id] }
          end
        when Array
          if request_pair?(value)
            [value]
          else
            value
          end
        else
          [value]
        end
      end

      def delegation_items(value)
        case value
        when nil
          []
        when Delegation
          [value]
        when Hash
          if network_hash?(value)
            [value]
          else
            value.map { |network, owner| [network, owner] }
          end
        when Array
          if delegation_pair?(value)
            [value]
          else
            value
          end
        else
          [value]
        end
      end

      def delegation_pair?(value)
        return false unless value.length == 2
        first = coerce_network(value[0], 'delegation') rescue nil
        second = coerce_network(value[1], 'delegation') rescue nil
        first && !second
      end

      def request_pair?(value)
        return false unless value.length == 2
        first = coerce_network(value[0], 'request') rescue nil
        second = coerce_network(value[1], 'request') rescue nil
        first && !second
      end

      def build_request(item)
        return item if item.is_a?(Request)

        case item
        when Hash
          network = item[:network] || item[:ipaddr] || item[:cidr] || item[:range]
          network ||= item[:prefix] if item[:prefix].is_a?(String) && item[:prefix].include?('/')
          if network.nil? && item[:address]
            prefix = item[:prefixlen] || item[:prefix_length] || item[:prefix]
            network = prefix ? "#{item[:address]}/#{prefix}" : item[:address]
          end
          id = item[:id] || item[:name] || item[:label] || item[:source]
          Request.new(coerce_network(network, 'request'), id)
        when Array
          Request.new(coerce_network(item[0], 'request'), item[1])
        else
          Request.new(coerce_network(item, 'request'))
        end
      end

      def build_delegation(item)
        return item if item.is_a?(Delegation)

        case item
        when Hash
          network = item[:network] || item[:ipaddr] || item[:cidr] || item[:range]
          network ||= item[:prefix] if item[:prefix].is_a?(String) && item[:prefix].include?('/')
          if network.nil? && item[:address]
            prefix = item[:prefixlen] || item[:prefix_length] || item[:prefix]
            network = prefix ? "#{item[:address]}/#{prefix}" : item[:address]
          end
          owner = item[:owner] || item[:group] || item[:name] || item[:delegated_to]
          Delegation.new(coerce_network(network, 'delegation'), owner, item[:id])
        when Array
          Delegation.new(coerce_network(item[0], 'delegation'), item[1], item[2])
        else
          Delegation.new(coerce_network(item, 'delegation'))
        end
      end
    end

    attr_reader :requests, :family, :bits

    def initialize(requests = nil, delegations = nil, **options)
      if requests.nil?
        requests = options[:requests] || options[:prefixes] || options[:networks]
      end
      if delegations.nil?
        delegations = options[:delegations] || options[:existing_delegations] ||
          options[:existing] || options[:delegation] || options[:delegated]
      end
      raise ArgumentError, 'requests are required' if requests.nil?

      @requests = self.class.request_items(requests).map { |item|
        self.class.build_request(item)
      }.sort_by { |request|
        [request.network.to_i, request.network.prefix, request.id]
      }
      @delegations = self.class.delegation_items(delegations).map { |item|
        self.class.build_delegation(item)
      }.sort_by { |delegation|
        [delegation.network.to_i, delegation.network.prefix,
         delegation.owner.to_s, delegation.id]
      }

      families = (@requests.map { |request| request.network.family } +
                  @delegations.map { |delegation| delegation.network.family }).uniq
      if families.length > 1
        raise AddressFamilyError, "all networks must use the same address family"
      end
      @family = families[0] || Socket::AF_INET6
      @bits = @family == Socket::AF_INET ? 32 : 128
      @quantum = @family == Socket::AF_INET ? 8 : 4

      build_entries
    end

    def input_delegations
      @delegations
    end

    def delegations
      delegated
    end

    alias existing_delegations delegations

    def each(&block)
      publish.each(&block)
    end

    def publish
      @publish_entries
    end

    alias published publish
    alias pending publish
    alias publishable publish
    alias to_publish publish
    alias allocations publish

    def delegated
      @delegated_entries
    end

    alias covered delegated
    alias preserved delegated
    alias existing delegated
    alias existing_entries delegated
    alias covered_entries delegated

    def entries
      (@publish_entries + @delegated_entries).sort_by { |entry|
        [entry.network.to_i, entry.network.prefix, entry.kind.to_s]
      }
    end

    def records
      entries
    end

    alias plan_records records

    def subdomains
      publish.map(&:subdomain)
    end

    alias names subdomains
    alias publish_names subdomains
    alias zones subdomains
    alias publish_subdomains subdomains

    def delegated_names
      delegated.map(&:subdomain)
    end

    alias delegated_zones delegated_names

    def networks
      publish.map(&:network)
    end

    alias coverage networks
    alias publish_coverage networks

    def delegated_coverage
      delegated.map(&:network)
    end

    def missing_coverage
      planned = self.class.union(
        (publish + delegated).map { |entry| interval(entry.network) },
      )
      requested = self.class.union(
        @requests.map { |request| interval(request.network) },
      )
      self.class.subtract(requested, planned).flat_map { |start_addr, end_addr|
        self.class.partition(start_addr, end_addr, @bits, @quantum).map { |block_start, block_end|
          self.class.network_from_interval(block_start, block_end, @bits, @family)
        }
      }
    end

    alias uncovered_coverage missing_coverage

    def complete?
      missing_coverage.empty?
    end

    def readback
      publish.map(&:readback)
    end

    alias readback_networks readback
    alias read_back readback
    alias read_back_networks readback

    def delegated_readback
      delegated.map(&:readback)
    end

    alias readback_delegated delegated_readback

    def verified?
      publish.all?(&:verified?) && delegated.all?(&:verified?)
    end

    def verify!
      return self if verified?
      invalid = (publish + delegated).reject(&:verified?)
      raise InvalidAddressError, "reverse readback mismatch: #{invalid.map(&:to_s).join(', ')}"
    end

    def request_report
      @requests.map { |request|
        published = publish.select { |entry| entry.sources.include?(request) }
        covered = delegated.select { |entry| entry.sources.include?(request) }
        {
          request: request.to_h,
          publish: published.map(&:to_s),
          delegated: covered.map(&:to_h),
          fully_delegated: published.empty? && !covered.empty?,
        }
      }
    end

    def report
      {
        publish: publish,
        published: subdomains,
        delegated: delegated,
        covered: delegated,
        requests: request_report,
        complete: complete?,
        verified: verified?,
      }
    end

    def to_h
      {
        publish: publish.map(&:to_h),
        published: subdomains,
        delegated: delegated.map(&:to_h),
        covered: delegated.map(&:to_h),
        requests: request_report,
        complete: complete?,
        verified: verified?,
      }
    end

    def [](key)
      report[key]
    end

    def inspect
      "#<#{self.class}: publish=#{subdomains.inspect} delegated=#{delegated_names.inspect}>"
    end

    private

    def interval(network)
      length = 1 << (@bits - network.prefix)
      [network.to_i, network.to_i + length - 1]
    end

    def build_entries
      request_intervals = @requests.map { |request| interval(request.network) }
      delegation_intervals = @delegations.map { |delegation| interval(delegation.network) }
      delegation_cuts = self.class.union(delegation_intervals)
      coverage = self.class.union(request_intervals)
      remaining = self.class.subtract(coverage, delegation_cuts)

      request_remaining = @requests.map { |request|
        [request, self.class.subtract([interval(request.network)], delegation_cuts)]
      }

      @publish_entries = remaining.flat_map { |start_addr, end_addr|
        self.class.partition(start_addr, end_addr, @bits, @quantum).map { |block_start, block_end|
          network = self.class.network_from_interval(block_start, block_end, @bits, @family)
          sources = request_remaining.select { |_request, pieces|
            pieces.any? { |piece_start, piece_end|
              self.class.intersects?(block_start, block_end, piece_start, piece_end)
            }
          }.map(&:first)
          Entry.new(network.reverse_network, network: network, sources: sources)
        }
      }.sort_by { |entry| [entry.network.to_i, entry.network.prefix] }

      delegated_by_key = {}
      @delegations.each do |delegation|
        delegation_start, delegation_end = interval(delegation.network)
        coverage.each do |coverage_start, coverage_end|
          start_addr = [delegation_start, coverage_start].max
          end_addr = [delegation_end, coverage_end].min
          next if start_addr > end_addr

          self.class.partition(start_addr, end_addr, @bits, @quantum).each do |block_start, block_end|
            network = self.class.network_from_interval(block_start, block_end, @bits, @family)
            sources = @requests.select { |request|
              request_start, request_end = interval(request.network)
              self.class.intersects?(request_start, request_end, block_start, block_end)
            }
            key = [delegation.owner, block_start, block_end]
            if delegated_by_key[key]
              delegated_by_key[key][:sources] |= sources
            else
              delegated_by_key[key] = {
                network: network,
                sources: sources,
                owners: [delegation.owner],
              }
            end
          end
        end
      end

      @delegated_entries = delegated_by_key.values.map { |data|
        Entry.new(data[:network].reverse_network,
                  network: data[:network],
                  sources: data[:sources].sort_by { |request|
                    [request.network.to_i, request.network.prefix, request.id]
                  },
                  owners: data[:owners],
                  kind: :existing_delegation)
      }.sort_by { |entry| [entry.network.to_i, entry.network.prefix, entry.owners] }
    end
  end

  ReverseDNSPlan = ReversePlan
  ReverseZonePlan = ReversePlan
  ReverseSubdomainPlan = ReversePlan
  ReversePlanner = ReversePlan
  ReverseDNSPlanner = ReversePlan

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
