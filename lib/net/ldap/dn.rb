# -*- ruby encoding: utf-8 -*-

##
# Objects of this class represent an LDAP DN ("Distinguished Name"). A DN
# ("Distinguished Name") is a unique identifier for an entry within an LDAP
# directory. It is made up of a number of other attributes strung together,
# to identify the entry in the tree.
#
# Each attribute that makes up a DN needs to have its value escaped so that
# the DN is valid. This class helps take care of that.
#
# A fully escaped DN needs to be unescaped when analysing its contents. This
# class also helps take care of that.
class Net::LDAP::DN
  ##
  # Initialize a DN, escaping as required. Pass in attributes in name/value
  # pairs. If there is a left over argument, it will be appended to the dn
  # without escaping (useful for a base string).
  #
  # Most uses of this class will be to escape a DN, rather than to parse it,
  # so storing the dn as an escaped String and parsing parts as required
  # with a state machine seems sensible.
  def initialize(*args)
    buffer = StringIO.new

    args.each_index do |index|
      buffer << "=" if index % 2 == 1
      buffer << "," if index % 2 == 0 && index != 0

      if index < args.length - 1 || index % 2 == 1
        buffer << Net::LDAP::DN.escape(args[index])
      else
        buffer << args[index]
      end
    end

    @dn = buffer.string
  end

  ##
  # Parse a DN into key value pairs using ASN from
  # http://tools.ietf.org/html/rfc2253 section 3.
  #
  # Multi-valued RDNs (attributes joined with an unescaped "+") are
  # flattened into the same stream of pairs. Use #each_rdn to retain the
  # real RDN hierarchy.
  def each_pair
    return to_enum(:each_pair) unless block_given?

    each_rdn do |rdn|
      rdn.each { |key, value| yield key, value }
    end
  end

  ##
  # Parse a DN into its real hierarchy of RDNs following RFC 4514.
  #
  # Each RDN is yielded as an array of +[key, value]+ pairs. A multi-valued
  # RDN (the attributes of a single node joined with a real unescaped "+")
  # yields one RDN containing several pairs, so the order in which those
  # pairs are written does not change which node the RDN names. Escaped
  # characters and hex pairs are decoded into the value, while the original
  # escaped representation stays available through #to_s.
  def each_rdn
    return to_enum(:each_rdn) unless block_given?

    input = @dn
    index = 0
    rdns = []

    while index < input.length
      raise Net::LDAP::InvalidDNError, "DN badly formed" if input[index] == ',' || input[index] == '+'

      rdn = []

      loop do
        key, index = read_key(input, index)
        value, index, terminator = read_value(input, index)
        rdn << [key, value]

        if terminator == :end
          index = input.length
          break
        elsif terminator == :plus
          index += 1 while index < input.length && input[index] == ' '
          raise Net::LDAP::InvalidDNError, "DN badly formed" if index >= input.length
          next
        else
          index += 1 while index < input.length && input[index] == ' '
          raise Net::LDAP::InvalidDNError, "DN badly formed" if index >= input.length
          break
        end
      end

      rdns << rdn
    end

    raise Net::LDAP::InvalidDNError, "DN badly formed" if rdns.empty?

    rdns.each { |rdn| yield rdn }
  end

  ##
  # Returns the DN as an array of RDNs. Each RDN is itself an array of
  # +[key, value]+ pairs belonging to the same node.
  def to_rdn_a
    each_rdn.to_a
  end

  ##
  # Two DNs name the same node when they contain the same RDNs in the same
  # hierarchy. Attribute type names are compared case-insensitively, while
  # values are compared byte for byte: this method never folds the case of
  # values because value matching rules are directory specific. The order of
  # the attribute pairs inside a multi-valued RDN is not significant, but a
  # repeated attribute type keeps every one of its values.
  def ==(other)
    return false unless other.is_a?(self.class)

    left = each_rdn.to_a
    right = other.each_rdn.to_a
    return false unless left.length == right.length

    left.zip(right).all? { |a, b| rdn_equal?(a, b) }
  end
  alias eql? ==

  ##
  # Returns true when this DN names an ancestor of +other+, i.e. its RDNs
  # form the trailing suffix of +other+. A DN is not its own ancestor. RDN
  # equality follows the same rules as #==.
  def ancestor?(other)
    return false unless other.is_a?(self.class)

    ancestor = each_rdn.to_a
    descendant = other.each_rdn.to_a
    return false unless ancestor.length < descendant.length

    descendant.last(ancestor.length)
              .zip(ancestor)
              .all? { |a, b| rdn_equal?(a, b) }
  end

  ##
  # Returns the DN of the immediate parent node, or nil when the DN is a
  # single RDN and therefore has no parent.
  def parent
    rdns = each_rdn.to_a
    return nil if rdns.length <= 1

    parent_rdns = rdns[1..]
    self.class.new(parent_rdns.map { |rdn| rdn_to_s(rdn) }.join(','))
  end

  ##
  # A DN made up of a single RDN has no parent in the directory tree.
  def root?
    each_rdn.to_a.length == 1
  end

  ##
  # Returns the DN as an array in the form expected by the constructor.
  def to_a
    a = []
    each_pair { |key, value| a << key << value }
    a
  end

  ##
  # Return the DN as an escaped string.
  def to_s
    @dn
  end

  # http://tools.ietf.org/html/rfc2253 section 2.4 lists these exceptions
  # for dn values. All of the following must be escaped in any normal string
  # using a single backslash ('\') as escape.
  ESCAPES = %w[, + " \\ < > ;]

  # Compiled character class regexp using the values from the above list, and
  # checking for a space or # at the start, or space at the end, of the
  # string.
  ESCAPE_RE = Regexp.new("(^ |^#| $|[" +
                         ESCAPES.map { |e| Regexp.escape(e) }.join +
                         "])")

  # Characters that may appear after a backslash as a literal escape rather
  # than a two-digit hex pair. RFC 4514 section 3.
  ESCAPED_LITERALS = (ESCAPES + ['=', '#', ' ']).freeze

  ##
  # Escape a string for use in a DN value
  def self.escape(string)
    string.gsub(ESCAPE_RE) { |char| "\\" + char }
  end

  private

  # Read an attribute type up to (but not including) its "=".
  def read_key(input, index)
    index += 1 while index < input.length && input[index] == ' '

    start = index
    index += 1 while index < input.length && input[index] != '='

    key = input[start...index].strip
    raise Net::LDAP::InvalidDNError, "DN badly formed" unless valid_key?(key)
    raise Net::LDAP::InvalidDNError, "DN badly formed" if input[index].nil?

    [key, index + 1]
  end

  # Read an attribute value. Returns the decoded value, the index just past
  # its terminator, and one of :comma, :plus or :end.
  def read_value(input, index)
    value = StringIO.new

    index += 1 while index < input.length && input[index] == ' '

    if input[index] == '"'
      index, terminator = read_quoted_value(input, index + 1, value)
    elsif input[index] == '#'
      index, terminator = read_hex_value(input, index, value)
    else
      index, terminator = read_string_value(input, index, value)
    end

    [value.string, index, terminator]
  end

  # Values written without surrounding quotes or a leading "#". Unescaped
  # spaces at the very start of the value are insignificant; every later
  # space is part of the value, including spaces before a separator.
  def read_string_value(input, index, value)
    started = false
    last_was_escape = false

    while index < input.length && input[index] != ',' && input[index] != '+'
      char = input[index]

      if !started && char == ' '
        index += 1
        last_was_escape = false
      elsif char == '"'
        return read_quoted_value(input, index + 1, value)
      elsif char == '\\'
        started = true
        decoded, index = decode_escape(input, index + 1)
        value << decoded
        last_was_escape = true
      elsif char == ' '
        value << char
        index += 1
        last_was_escape = false
      else
        started = true
        value << char
        index += 1
        last_was_escape = false
      end
    end

    raise Net::LDAP::InvalidDNError, "DN badly formed" if last_was_escape && index >= input.length

    terminator = terminator_for(input, index)
    index += 1 unless terminator == :end

    [index, terminator]
  end

  # Values wrapped in double quotes. The quotes are not part of the value.
  def read_quoted_value(input, index, value)
    while index < input.length && input[index] != '"'
      char = input[index]

      if char == '\\'
        decoded, index = decode_escape(input, index + 1)
        value << decoded
      else
        value << char
        index += 1
      end
    end

    raise Net::LDAP::InvalidDNError, "DN badly formed" if input[index].nil?

    index += 1 # skip the closing quote
    index += 1 while index < input.length && input[index] == ' '

    terminator = terminator_for(input, index)
    index += 1 unless terminator == :end

    [index, terminator]
  end

  # Values written as "#" followed by an even number of hex digits. The
  # "#" and the original hex spelling are retained in the decoded value.
  def read_hex_value(input, index, value)
    index += 1 while index < input.length && input[index] == ' '

    value << input[index]
    index += 1
    hex_digits = 0

    while index < input.length && input[index] =~ /[0-9a-fA-F]/
      value << input[index]
      hex_digits += 1
      index += 1
    end

    raise Net::LDAP::InvalidDNError, "DN badly formed" if hex_digits.zero? || hex_digits.odd?

    index += 1 while index < input.length && input[index] == ' '

    terminator = terminator_for(input, index)
    index += 1 unless terminator == :end

    [index, terminator]
  end

  # Decode an escaped character starting at +index+. Hex escapes decode to
  # the represented byte while any other escaped character stays literal.
  def decode_escape(input, index)
    char = input[index]
    raise Net::LDAP::InvalidDNError, "DN badly formed" if char.nil?

    if char =~ /[0-9a-fA-F]/
      following = input[index + 1]
      raise Net::LDAP::InvalidDNError, "DN badly formed" unless following =~ /[0-9a-fA-F]/

      ["#{char}#{following}".to_i(16).chr, index + 2]
    else
      raise Net::LDAP::InvalidDNError, "DN badly formed" unless ESCAPED_LITERALS.include?(char)

      [char, index + 1]
    end
  end

  def terminator_for(input, index)
    return :end if index >= input.length

    input[index] == '+' ? :plus : :comma
  end

  # Attribute types are either a dotted decimal OID or a descriptive name.
  def valid_key?(key)
    return false if key.empty?

    if key[0] =~ /[0-9]/
      key =~ /\A[0-9]+(?:\.[0-9]+)*\z/
    else
      key =~ /\A[A-Za-z][A-Za-z0-9-]*\z/
    end
  end

  # Compare two attribute pairs. The type is case-insensitive while the
  # value stays an exact byte comparison.
  def pair_equal?(left, right)
    left[0].casecmp?(right[0]) && left[1] == right[1]
  end

  # Multi-valued RDNs are equal as multisets, so pair order does not matter
  # and a repeated attribute type preserves each of its values.
  def rdn_equal?(left, right)
    return false unless left.length == right.length

    remaining = right.dup
    left.all? do |pair|
      matched = remaining.index { |candidate| pair_equal?(pair, candidate) }
      remaining.delete_at(matched) if matched
      !matched.nil?
    end
  end

  # Rebuild a parsed RDN as an escaped DN fragment.
  def rdn_to_s(rdn)
    rdn.map { |key, value| "#{key}=#{self.class.escape(value)}" }.join('+')
  end

  ##
  # Proxy all other requests to the string object, because a DN is mainly
  # used within the library as a string
  def method_missing(method, *args, &block)
    @dn.send(method, *args, &block)
  end
end
